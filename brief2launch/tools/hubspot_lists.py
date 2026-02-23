"""Tool 3 — Create or update a HubSpot dynamic contact list from campaign criteria.

Uses HubSpot CRM v3 Lists API (/crm/v3/lists).

Filter architecture (v3 constraints):
  - Root branch MUST be OR.
  - Root OR contains one or more AND branches (HubSpot limit: <250 total filters).
  - AND branches CANNOT have sub-branches (only UNIFIED_EVENTS / ASSOCIATION allowed).
  - ENUMERATION properties → IS_ANY_OF with values[] (one filter for all values).
    → lifecyclestage (built-in, with custom underscore values), segment.
  - STRING properties → STRING (single value) or MULTISTRING (multiple values).
    → industry, country, jobtitle all use MULTISTRING IS_EQUAL_TO / CONTAINS
      so multiple values collapse into a single base_filter, avoiding the
      cross-product explosion that previously exceeded HubSpot's 250-filter cap.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from itertools import product as cartesian_product

from hubspot.client import HubSpotClient, HubSpotError

from tools.utils import safe_loads

logger = logging.getLogger(__name__)

# Exact internal values for the 'segment' dropdown property.
_SEGMENT_VALUES: frozenset[str] = frozenset(
    ["B2B_Enterprise", "B2B_SMB", "B2C_Entertainment", "B2C_Finance", "B2C_Gaming", "B2C_Sports"]
)

# Map common LLM industry outputs → exact HubSpot property values (title-case).
_INDUSTRY_NORMALIZE: dict[str, str] = {
    "gaming": "Gaming",
    "education": "Education",
    "technology": "Technology",
    "tech": "Technology",
    "healthcare": "Healthcare",
    "health care": "Healthcare",
    "travel": "Travel",
    "media": "Media",
    "finance": "Finance",
    "financial_services": "Finance",
    "financial services": "Finance",
    "fintech": "Finance",
    "automotive": "Automotive",
    "auto": "Automotive",
    "real_estate": "Real Estate",
    "real estate": "Real Estate",
    "retail": "Retail",
    "ecommerce": "Retail",
    "e-commerce": "Retail",
    "sports": "Gaming",  # no Sports industry — closest is Gaming
    "saas": "Technology",
    "software": "Technology",
    "cpg": "Retail",
}


def _normalize_industry(raw: str) -> str:
    """Map any LLM industry output to the exact HubSpot property value."""
    key = raw.lower().strip()
    return _INDUSTRY_NORMALIZE.get(key, raw)  # pass through if already correct


# Map common LLM job title outputs → exact HubSpot property values.
_JOB_TITLE_NORMALIZE: dict[str, str] = {
    "brand director": "Brand Director",
    "director of brand": "Brand Director",
    "cmo": "CMO",
    "chief marketing officer": "CMO",
    "content lead": "Content Lead",
    "head of content": "Content Lead",
    "content manager": "Content Lead",
    "content strategist": "Content Lead",
    "demand gen manager": "Demand Gen Manager",
    "demand generation manager": "Demand Gen Manager",
    "demand generation lead": "Demand Gen Manager",
    "digital strategist": "Digital Strategist",
    "digital marketing strategist": "Digital Strategist",
    "growth lead": "Growth Lead",
    "growth manager": "Growth Lead",
    "head of growth": "Growth Lead",
    "marketing manager": "Marketing Manager",
    "media planner": "Media Planner",
    "media buyer": "Media Planner",
    "performance marketer": "Performance Marketer",
    "performance marketing manager": "Performance Marketer",
    "performance marketing lead": "Performance Marketer",
    "vp marketing": "VP Marketing",
    "vp of marketing": "VP Marketing",
    "vice president marketing": "VP Marketing",
    "vice president of marketing": "VP Marketing",
}


def _normalize_job_title(raw: str) -> str:
    """Map any LLM job title output to the exact HubSpot property value."""
    key = raw.lower().strip()
    return _JOB_TITLE_NORMALIZE.get(key, raw)  # pass through if already correct


_LIFECYCLE_STAGE_MAP = {
    "lead": "lead",
    "marketing_qualified_lead": "marketingqualifiedlead",
    "marketingqualifiedlead": "marketingqualifiedlead",
    "mql": "marketingqualifiedlead",
    "sales_qualified_lead": "salesqualifiedlead",
    "salesqualifiedlead": "salesqualifiedlead",
    "sql": "salesqualifiedlead",
    "opportunity": "opportunity",
    "customer": "customer",
    "evangelist": "evangelist",
    "subscriber": "subscriber",
    "other": "other",
}

# ── v3 filter helpers ─────────────────────────────────────────────────────────


def _enum(prop: str, vals: list[str], operator: str | None = None) -> dict:
    """ENUMERATION filter — uses 'values' array for all operators.

    Valid operators: IS_ANY_OF, IS_NONE_OF, IS_EXACTLY, IS_NOT_EXACTLY,
    CONTAINS_ALL, DOES_NOT_CONTAIN_ALL (and HAS_EVER_*/HAS_NEVER_* variants).
    IS_EQUAL_TO / IS_NOT_EQUAL_TO are STRING operators and are NOT valid here.
    Use IS_ANY_OF for inclusion (works for 1 or N values) and IS_NONE_OF for exclusion.
    """
    op = operator or "IS_ANY_OF"
    return {
        "filterType": "PROPERTY",
        "property": prop,
        "operation": {
            "operationType": "ENUMERATION",
            "operator": op,
            "includeObjectsWithNoValueSet": False,
            "values": [str(v) for v in vals],
        },
    }


def _str_f(prop: str, operator: str, value: str) -> dict:
    """STRING filter with a single value."""
    return {
        "filterType": "PROPERTY",
        "property": prop,
        "operation": {
            "operationType": "STRING",
            "operator": operator,
            "includeObjectsWithNoValueSet": False,
            "value": str(value),
        },
    }


def _multistr_f(prop: str, vals: list[str], operator: str = "IS_EQUAL_TO") -> dict:
    """MULTISTRING filter — for STRING-type properties that accept multiple values.

    HubSpot 'industry' (and similar plain-text string properties) have field type
    STRING, not ENUMERATION, so their valid operationTypes are STRING / MULTISTRING.
    MULTISTRING valid operators: IS_EQUAL_TO, IS_NOT_EQUAL_TO, CONTAINS,
    CONTAINS_EXACTLY, DOES_NOT_CONTAIN, DOES_NOT_CONTAIN_EXACTLY, STARTS_WITH,
    ENDS_WITH.  Use IS_EQUAL_TO with a values[] array for "equals any of" logic.
    """
    return {
        "filterType": "PROPERTY",
        "property": prop,
        "operation": {
            "operationType": "MULTISTRING",
            "operator": operator,
            "includeObjectsWithNoValueSet": False,
            "values": [str(v) for v in vals],
        },
    }


def _num_f(prop: str, operator: str, value) -> dict:
    """NUMBER filter — value is passed as a Python number (not string)."""
    return {
        "filterType": "PROPERTY",
        "property": prop,
        "operation": {
            "operationType": "NUMBER",
            "operator": operator,
            "includeObjectsWithNoValueSet": False,
            "value": value,
        },
    }


def _bool_f(prop: str, value: bool) -> dict:
    """BOOL filter."""
    return {
        "filterType": "PROPERTY",
        "property": prop,
        "operation": {
            "operationType": "BOOL",
            "operator": "IS_EQUAL_TO",
            "includeObjectsWithNoValueSet": False,
            "value": "true" if value else "false",
        },
    }


# ── Behavioral keyword → v3 filter map ───────────────────────────────────────
_BEHAVIORAL_KEYWORDS: list[tuple[str, dict]] = [
    ("pricing", _bool_f("has_visited_pricing", True)),
    ("demo", _str_f("hs_analytics_last_url", "CONTAINS", "/demo")),
    ("contact", _str_f("hs_analytics_last_url", "CONTAINS", "/contact")),
    ("blog", _str_f("hs_analytics_last_url", "CONTAINS", "/blog")),
    ("form", _bool_f("has_submitted_form", True)),
    ("opened email", _num_f("email_open_rate", "IS_GREATER_THAN", 0)),
    ("open rate", _num_f("email_open_rate", "IS_GREATER_THAN", 25)),
    ("engaged", _num_f("email_open_rate", "IS_GREATER_THAN", 20)),
    ("click rate", _num_f("email_click_rate", "IS_GREATER_THAN", 3)),
    ("page view", _num_f("page_views_30d", "IS_GREATER_THAN", 5)),
    ("browsed", _num_f("page_views_30d", "IS_GREATER_THAN", 5)),
    ("session", _num_f("sessions_30d", "IS_GREATER_THAN", 2)),
    ("returning", _num_f("sessions_30d", "IS_GREATER_THAN", 2)),
]


def _behavioral_filter(text: str) -> dict | None:
    lower = text.lower()
    for keyword, fdef in _BEHAVIORAL_KEYWORDS:
        if keyword in lower:
            return fdef
    return None


def _build_filter_branch(
    base_filters: list[dict],
    or_sets: list[list[dict]],
) -> dict:
    """Build the HubSpot v3 filter branch tree.

    Root is OR; each child is an AND branch (v3 constraint: AND branches cannot
    have sub-branches, so cross-product is used for multi-value STRING fields).

    base_filters: scalar filters applied in every AND branch (ENUM IS_ANY_OF,
                  NUMBER, BOOL, etc.)
    or_sets: one list per STRING multi-value field; each list contains one
             filter per value. Cross-product creates all AND branch combinations.
    """
    if or_sets:
        combos = list(cartesian_product(*or_sets))
        and_branches = [
            {
                "filterBranchType": "AND",
                "filterBranches": [],
                "filters": base_filters + list(combo),
            }
            for combo in combos
        ]
        n_branches = len(combos)
        filters_each = len(base_filters) + len(or_sets)
        logger.info(
            "Filter tree: %d AND branches × %d filters = %d total",
            n_branches, filters_each, n_branches * filters_each,
        )
    else:
        and_branches = [
            {
                "filterBranchType": "AND",
                "filterBranches": [],
                "filters": base_filters,
            }
        ]

    return {
        "filterBranchType": "OR",   # v3: root must be OR
        "filterBranches": and_branches,
        "filters": [],
    }


def create_or_update_list(
    campaign_brief_json: str,
    existing_list_id: str | None = None,
) -> dict:
    """Create or update a HubSpot dynamic contact list for the campaign audience.

    Uses HubSpot CRM v3 Lists API (/crm/v3/lists).

    ENUMERATION fields (industry, lifecycle, segment) → IS_ANY_OF with values[]
    STRING multi-value fields (country, jobtitle) → cross-product OR groups
    All other conditions → scalar base filters in every AND branch

    Args:
        campaign_brief_json: JSON-encoded CampaignBrief dict with audience fields.
        existing_list_id: HubSpot list ID to update filters on; None to create.

    Returns:
        Dict with list_id, list_name, contact_count, and hubspot_url.
        Returns {"error": ..., "list_id": None, ...} on API failure.
    """
    campaign_brief = safe_loads(campaign_brief_json, {})
    portal_id = os.environ.get("HUBSPOT_PORTAL_ID", "")
    slug = campaign_brief.get("campaign_slug", "campaign")
    list_name = f"AUD_{slug}"

    # ── Debug: log every audience field so filter gaps are immediately visible ──
    logger.info(
        "create_or_update_list received fields — "
        "industry=%r  region=%r  job_titles=%r  lifecycle_stages=%r  "
        "lifecycle_stage=%r  lead_score_threshold=%r  lead_score_max=%r  "
        "segment=%r  is_b2b=%r  behavioral_filters=%r  exclusions=%r",
        campaign_brief.get("industry"),
        campaign_brief.get("region"),
        campaign_brief.get("job_titles"),
        campaign_brief.get("lifecycle_stages"),
        campaign_brief.get("lifecycle_stage"),
        campaign_brief.get("lead_score_threshold"),
        campaign_brief.get("lead_score_max"),
        campaign_brief.get("segment"),
        campaign_brief.get("is_b2b"),
        campaign_brief.get("behavioral_filters"),
        campaign_brief.get("exclusions"),
    )

    # Scalar AND conditions (appear in every AND branch).
    base_filters: list[dict] = []
    # OR sets for STRING multi-value fields → cross-product'd into AND branches.
    or_sets: list[list[dict]] = []

    # ── Industry (STRING type → MULTISTRING IS_ANY_OF for multi-value) ─────────
    # HubSpot's 'industry' property has field type STRING (not ENUMERATION), so
    # operationType must be STRING (single) or MULTISTRING (multiple values).
    if campaign_brief.get("industry"):
        vals = [_normalize_industry(str(v)) for v in campaign_brief["industry"]]
        if len(vals) == 1:
            base_filters.append(_str_f("industry", "IS_EQUAL_TO", vals[0]))
        else:
            base_filters.append(_multistr_f("industry", vals))

    # ── Region → country (MULTISTRING IS_EQUAL_TO — "equals any of") ──────────
    # Collapse all country values into one MULTISTRING filter instead of
    # cross-producting into OR branches (avoids the filter-count explosion).
    if campaign_brief.get("region"):
        vals = [str(v) for v in campaign_brief["region"]]
        if len(vals) == 1:
            base_filters.append(_str_f("country", "IS_EQUAL_TO", vals[0]))
        else:
            base_filters.append(_multistr_f("country", vals, "IS_EQUAL_TO"))

    # ── Job titles (MULTISTRING CONTAINS — "contains any of") ────────────────
    # Same approach: single MULTISTRING filter instead of or_sets cross-product.
    if campaign_brief.get("job_titles"):
        vals = [_normalize_job_title(str(v)) for v in campaign_brief["job_titles"]]
        if len(vals) == 1:
            base_filters.append(_str_f("jobtitle", "CONTAINS", vals[0]))
        else:
            base_filters.append(_multistr_f("jobtitle", vals, "CONTAINS"))

    # ── Lifecycle stage(s) (ENUMERATION → IS_ANY_OF, single filter) ──────────
    stages = campaign_brief.get("lifecycle_stages") or []
    if not stages and campaign_brief.get("lifecycle_stage"):
        stages = [campaign_brief["lifecycle_stage"]]
    if stages:
        base_filters.append(_enum("lifecyclestage", [str(s) for s in stages]))

    # ── Lead score — minimum (NUMBER) ────────────────────────────────────────
    # 'lead_score' is a custom contact property (not HubSpot's built-in hubspotscore).
    if campaign_brief.get("lead_score_threshold"):
        base_filters.append(
            _num_f("lead_score", "IS_GREATER_THAN", campaign_brief["lead_score_threshold"])
        )

    # ── Lead score — maximum (NUMBER) ────────────────────────────────────────
    if campaign_brief.get("lead_score_max"):
        base_filters.append(
            _num_f("lead_score", "IS_LESS_THAN", campaign_brief["lead_score_max"])
        )

    # ── Segment (ENUMERATION → IS_ANY_OF) ────────────────────────────────────
    if campaign_brief.get("segment"):
        vals_raw = campaign_brief["segment"]
        vals = [str(v) for v in vals_raw] if isinstance(vals_raw, list) else [str(vals_raw)]
        base_filters.append(_enum("segment", vals))

    # ── is_b2b (BOOL) ────────────────────────────────────────────────────────
    if campaign_brief.get("is_b2b") is not None:
        base_filters.append(_bool_f("is_b2b", bool(campaign_brief["is_b2b"])))

    # ── reddit_user (BOOL) ───────────────────────────────────────────────────
    if campaign_brief.get("reddit_user") is not None:
        base_filters.append(_bool_f("reddit_user", bool(campaign_brief["reddit_user"])))

    # ── opted_in_email → email_opted_out inverted (BOOL) ─────────────────────
    if campaign_brief.get("opted_in_email") is not None:
        base_filters.append(
            _bool_f("email_opted_out", not bool(campaign_brief["opted_in_email"]))
        )

    # ── Company size — min (NUMBER) ───────────────────────────────────────────
    if campaign_brief.get("company_size_min"):
        base_filters.append(
            _num_f("employee_count", "IS_GREATER_THAN", campaign_brief["company_size_min"])
        )

    # ── Company size — max (NUMBER) ───────────────────────────────────────────
    if campaign_brief.get("company_size_max"):
        base_filters.append(
            _num_f("employee_count", "IS_LESS_THAN", campaign_brief["company_size_max"])
        )

    # ── Inactive for N+ days (NUMBER ms timestamp) ────────────────────────────
    if campaign_brief.get("inactive_days_min"):
        cutoff_ts = int(
            (datetime.now(timezone.utc) - timedelta(days=campaign_brief["inactive_days_min"]))
            .timestamp() * 1000
        )
        base_filters.append(_num_f("last_activity_date", "IS_LESS_THAN", cutoff_ts))

    # ── Created within last N days (NUMBER ms timestamp) ─────────────────────
    if campaign_brief.get("created_within_days"):
        cutoff_ts = int(
            (datetime.now(timezone.utc) - timedelta(days=campaign_brief["created_within_days"]))
            .timestamp() * 1000
        )
        base_filters.append(_num_f("original_created_date", "IS_GREATER_THAN", cutoff_ts))

    # ── Deal value — min/max (NUMBER) ─────────────────────────────────────────
    if campaign_brief.get("deal_value_min") is not None:
        base_filters.append(
            _num_f("deal_value_usd", "IS_GREATER_THAN", campaign_brief["deal_value_min"])
        )
    if campaign_brief.get("deal_value_max") is not None:
        base_filters.append(
            _num_f("deal_value_usd", "IS_LESS_THAN", campaign_brief["deal_value_max"])
        )

    # ── Behavioral filters ────────────────────────────────────────────────────
    for bf_text in campaign_brief.get("behavioral_filters") or []:
        bf = _behavioral_filter(bf_text)
        if bf:
            base_filters.append(bf)
        else:
            logger.warning("No filter mapping found for behavioral filter: %s", bf_text)

    # ── Exclusions (NOT conditions) ───────────────────────────────────────────
    for excl in campaign_brief.get("exclusions") or []:
        excl_lower = excl.lower().strip()
        if "@" in excl_lower or (
            "." in excl_lower and excl_lower not in _LIFECYCLE_STAGE_MAP
        ):
            domain = excl_lower.lstrip("@")
            base_filters.append(_str_f("email", "DOES_NOT_CONTAIN", domain))
        elif excl_lower in _LIFECYCLE_STAGE_MAP:
            base_filters.append(
                _enum("lifecyclestage", [_LIFECYCLE_STAGE_MAP[excl_lower]], "IS_NONE_OF")
            )
        elif excl in _SEGMENT_VALUES or excl_lower.replace(" ", "_") in {
            v.lower() for v in _SEGMENT_VALUES
        }:
            # Match exact segment value (case-insensitive lookup, emit original case)
            matched = next(
                v for v in _SEGMENT_VALUES if v.lower() == excl_lower.replace(" ", "_")
                or v == excl
            )
            base_filters.append(_enum("segment", [matched], "IS_NONE_OF"))
        else:
            logger.warning("Could not map exclusion to a filter: %s", excl)

    # ── Fallback: avoid empty filter set ─────────────────────────────────────
    # ALL_PROPERTY / IS_KNOWN checks that the email property has any value,
    # which is a safe "match all real contacts" guard without using STRING operators.
    if not base_filters and not or_sets:
        logger.warning("No filters generated; list will match all contacts")
        base_filters.append({
            "filterType": "PROPERTY",
            "property": "email",
            "operation": {
                "operationType": "ALL_PROPERTY",
                "operator": "IS_KNOWN",
                "includeObjectsWithNoValueSet": False,
            },
        })

    # ── Build filter branch and call API ─────────────────────────────────────
    filter_branch = _build_filter_branch(base_filters, or_sets)

    client = HubSpotClient()
    try:
        if existing_list_id and str(existing_list_id).lower() not in ("none", "null", ""):
            client.put(
                f"/crm/v3/lists/{existing_list_id}/filter-branch",
                body=filter_branch,
            )
            list_id = str(existing_list_id)
            logger.info("Updated filters on HubSpot list %s (%s)", list_id, list_name)
        else:
            payload = {
                "name": list_name,
                "objectTypeId": "0-1",
                "processingType": "DYNAMIC",
                "filterBranch": filter_branch,
            }
            try:
                resp = client.post("/crm/v3/lists", body=payload)
                list_id = str(resp.get("listId") or resp.get("id") or "")
                logger.info("Created HubSpot list '%s' id=%s", list_name, list_id)
            except HubSpotError as dup_exc:
                if "already exist" not in str(dup_exc).lower():
                    raise
                # List already exists from a previous run — find its ID and update filters.
                logger.info(
                    "List '%s' already exists; searching for its ID to update filters",
                    list_name,
                )
                search_resp = client.post(
                    "/crm/v3/lists/search",
                    body={"query": list_name, "count": 10},
                )
                existing = next(
                    (l for l in search_resp.get("lists", []) if l.get("name") == list_name),
                    None,
                )
                if not existing:
                    raise
                list_id = str(existing.get("listId") or existing.get("id") or "")
                logger.info(
                    "Found existing list '%s': id=%s fields=%s",
                    list_name, list_id, list(existing.keys()),
                )
                try:
                    client.put(
                        f"/crm/v3/lists/{list_id}/filter-branch",
                        body=filter_branch,
                    )
                    logger.info(
                        "Updated filters on existing list '%s' id=%s", list_name, list_id
                    )
                except HubSpotError as update_exc:
                    # Filter-branch update failed (e.g. list created via legacy API
                    # and not accessible via v3 filter-branch endpoint).
                    # Reuse the existing list as-is and continue.
                    logger.warning(
                        "Could not update filters on existing list %s: %s — "
                        "reusing list as-is",
                        list_id, update_exc,
                    )
    except HubSpotError as exc:
        logger.error("HubSpot list operation failed: %s", exc)
        return {
            "error": str(exc),
            "list_id": None,
            "list_name": list_name,
            "contact_count": 0,
            "hubspot_url": "",
        }
    finally:
        client.close()

    # Fetch membership count
    contact_count = 0
    try:
        meta = HubSpotClient().get(f"/crm/v3/lists/{list_id}")
        contact_count = meta.get("membershipCount") or meta.get("size") or 0
    except Exception as exc:
        logger.warning("Could not fetch list size: %s", exc)

    hubspot_url = f"https://app.hubspot.com/contacts/{portal_id}/objectLists/{list_id}/filters"
    return {
        "list_id": list_id,
        "list_name": list_name,
        "contact_count": contact_count,
        "hubspot_url": hubspot_url,
    }
