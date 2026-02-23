"""Tool 1 — Parse a natural-language campaign brief into a structured dict."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime

from google import genai

logger = logging.getLogger(__name__)

# Valid internal values for the built-in HubSpot 'lifecyclestage' property.
_LIFECYCLE_STAGES = frozenset(
    [
        "lead",
        "marketingqualifiedlead",
        "salesqualifiedlead",
        "opportunity",
        "customer",
        "evangelist",
        "subscriber",
        "other",
    ]
)

# Map any LLM variant → exact HubSpot internal value (no underscores).
_STAGE_NORMALIZE: dict[str, str] = {
    "lead": "lead",
    "marketingqualifiedlead": "marketingqualifiedlead",
    "marketing_qualified_lead": "marketingqualifiedlead",
    "mql": "marketingqualifiedlead",
    "salesqualifiedlead": "salesqualifiedlead",
    "sales_qualified_lead": "salesqualifiedlead",
    "sql": "salesqualifiedlead",
    "opportunity": "opportunity",
    "customer": "customer",
    "evangelist": "evangelist",
    "subscriber": "subscriber",
    "other": "other",
}


def _normalize_stage(raw: str) -> str:
    """Normalize any lifecycle stage text to the custom property value format."""
    key = raw.lower().strip().replace(" ", "_").replace("-", "_")
    key = re.sub(r"_+", "_", key)
    if key in _STAGE_NORMALIZE:
        return _STAGE_NORMALIZE[key]
    # Try without underscores (catches 'marketingqualifiedlead' → key lookup)
    no_under = key.replace("_", "")
    if no_under in _STAGE_NORMALIZE:
        return _STAGE_NORMALIZE[no_under]
    return "lead"  # safe default

_PARSE_PROMPT = """\
You are a HubSpot marketing operations specialist. Parse the following campaign brief
into a structured JSON object. Return ONLY valid JSON — no markdown fences, no prose.

Campaign Brief:
{brief}

Return a JSON object with exactly these keys:

── CORE ────────────────────────────────────────────────────────────────────────
  "objective"           : string — one sentence campaign goal
  "cta"                 : string — primary call-to-action
  "tone"                : string or null
  "timing"              : "send_now" or "evergreen"

── STANDARD HUBSPOT AUDIENCE ───────────────────────────────────────────────────
  "industry"            : list[str] — exact industry property values (case-sensitive)
                          Valid values: Gaming, Education, Technology, Healthcare, Travel,
                          Media, Finance, Automotive, Real Estate, Retail
                          Use the closest match; do NOT invent values outside this list.
  "region"              : list[str] — ISO-3166-1 alpha-2 country codes
                          (US, CA, GB, AU, IN, JP, SG, DE, FR, etc.)
                          For regions like "APAC" expand to country codes: [AU, IN, JP, SG, NZ]
                          For "NA" use: [US, CA]  For "EMEA" use: [GB, DE, FR, NL, SE, AE]
  "job_titles"          : list[str] — map job titles from the brief to the closest exact values:
                          Brand Director, CMO, Content Lead, Demand Gen Manager,
                          Digital Strategist, Growth Lead, Marketing Manager,
                          Media Planner, Performance Marketer, VP Marketing
                          Use exact capitalisation; empty list if none mentioned.
  "lifecycle_stages"    : list[str] — all stages to INCLUDE (OR logic between them)
                          values: lead | marketingqualifiedlead | salesqualifiedlead |
                                  opportunity | customer | evangelist | subscriber | other
                          Example: ["lead", "subscriber"] for top-of-funnel
  "lifecycle_stage"     : string — primary/single lifecycle stage (first from lifecycle_stages,
                          or the main stage if only one)
  "lead_score_threshold": integer or null — minimum hubspotscore (contacts >= this score)
  "lead_score_max"      : integer or null — maximum hubspotscore (for re-engagement of lower scores)

── CUSTOM PROPERTIES (from contact CSV) ────────────────────────────────────────
  "segment"             : list[str] — audience segment values (exact internal values)
                          Valid values: B2B_Enterprise, B2B_SMB, B2C_Entertainment,
                          B2C_Finance, B2C_Gaming, B2C_Sports
                          Use exact string; empty list if none mentioned.
  "is_b2b"              : true | false | null — filter by B2B contacts only
  "reddit_user"         : true | false | null — filter by reddit_user property
  "opted_in_email"      : true | false | null — filter by email opt-in status

── COMPANY SIZE (numberofemployees) ────────────────────────────────────────────
  "company_size_min"    : integer or null — e.g. 1000 for "enterprise 1000+"
  "company_size_max"    : integer or null — e.g. 200 for "SMB under 200"

── DATE-BASED FILTERS ──────────────────────────────────────────────────────────
  "inactive_days_min"   : integer or null — contacts whose last_activity_date is
                          MORE than N days ago (e.g. 60 for "inactive 60+ days")
  "created_within_days" : integer or null — contacts created within last N days
                          (e.g. 30 for "new customers in last 30 days")

── DEAL VALUE FILTERS ──────────────────────────────────────────────────────────
  "deal_value_min"      : number or null — deal_value_usd >= this amount
  "deal_value_max"      : number or null — deal_value_usd <= this amount
                          (e.g. 5000 for "customers spending less than $5000/month")

── BEHAVIORAL & EXCLUSIONS ─────────────────────────────────────────────────────
  "behavioral_filters"  : list[str] — plain-text behavioral criteria
                          (e.g. "visited pricing page", "submitted form", "opened email")
  "exclusions"          : list[str] — what to EXCLUDE:
                          domains: "competitor.com", "@internal.com"
                          lifecycle stages: "customer", "evangelist"
                          segments: "B2B_SMB" if excluding a segment

── EMAIL SEQUENCE ───────────────────────────────────────────────────────────────
  "email_cadence"       : list of {{"step_number": int, "delay_days": int}}
                          delay_days = cumulative days from start (step 1 = 0)

IMPORTANT RULES:
- If brief says "exclude existing customers" → add "customer" to exclusions
- If brief mentions re-engagement or win-back → set inactive_days_min appropriately
- If brief says "new signups last 30 days" → set created_within_days = 30
- If brief mentions company size range → set company_size_min and/or company_size_max
- If brief mentions upsell to customers spending under $X → set deal_value_max = X
- Always populate lifecycle_stages as a list; also set lifecycle_stage to the primary one
"""


def parse_brief(raw_brief: str) -> dict:
    """Parse a natural-language campaign brief into a structured CampaignBrief dict.

    Uses Gemini to extract and normalize all campaign fields, then generates a
    deterministic campaign_key (SHA-256) and a human-readable campaign_slug.

    Args:
        raw_brief: The raw campaign brief text provided by the user.

    Returns:
        A dict matching the CampaignBrief schema, including campaign_key and
        campaign_slug. Returns {"error": "..."} on unrecoverable failure.
    """
    api_key = os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        return {"error": "GOOGLE_API_KEY is not set"}

    client = genai.Client(api_key=api_key)

    prompt = _PARSE_PROMPT.format(brief=raw_brief)
    try:
        response = client.models.generate_content(
            model="gemini-3-flash-preview",
            contents=prompt,
        )
        text = response.text.strip()
        # Strip markdown code fences if the model wraps the JSON
        text = re.sub(r"^```[a-z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
        parsed: dict = json.loads(text)
    except Exception as exc:
        logger.error("LLM parse failed: %s", exc)
        return {"error": f"Failed to parse brief with LLM: {exc}"}

    # ── Normalise lifecycle stages → custom property underscore format ────────
    parsed["lifecycle_stage"] = _normalize_stage(
        str(parsed.get("lifecycle_stage") or "lead")
    )
    parsed["lifecycle_stages"] = [
        _normalize_stage(str(s)) for s in (parsed.get("lifecycle_stages") or [])
    ]

    # ── Validate properties exist in HubSpot ─────────────────────────────────
    try:
        from hubspot.client import HubSpotClient

        with HubSpotClient() as client:
            props_resp = client.get("/crm/v3/properties/contacts")
        valid_props = {p["name"] for p in props_resp.get("results", [])}
        logger.info("Fetched %d contact property names from HubSpot", len(valid_props))
    except Exception as exc:
        logger.warning("Could not validate HubSpot contact properties: %s", exc)

    # ── Generate deterministic campaign_key ──────────────────────────────────
    key_source = {
        "objective": parsed.get("objective", ""),
        "industry": sorted(parsed.get("industry") or []),
        "region": sorted(parsed.get("region") or []),
        "job_titles": sorted(parsed.get("job_titles") or []),
        "lifecycle_stages": sorted(parsed.get("lifecycle_stages") or [parsed.get("lifecycle_stage", "lead")]),
        "lead_score_threshold": parsed.get("lead_score_threshold"),
        "lead_score_max": parsed.get("lead_score_max"),
        "segment": sorted(parsed.get("segment") or []),
        "is_b2b": parsed.get("is_b2b"),
        "reddit_user": parsed.get("reddit_user"),
        "opted_in_email": parsed.get("opted_in_email"),
        "company_size_min": parsed.get("company_size_min"),
        "company_size_max": parsed.get("company_size_max"),
        "inactive_days_min": parsed.get("inactive_days_min"),
        "created_within_days": parsed.get("created_within_days"),
        "deal_value_min": parsed.get("deal_value_min"),
        "deal_value_max": parsed.get("deal_value_max"),
        "behavioral_filters": sorted(parsed.get("behavioral_filters") or []),
        "exclusions": sorted(parsed.get("exclusions") or []),
        "email_cadence": parsed.get("email_cadence") or [],
        "cta": parsed.get("cta", ""),
        "tone": parsed.get("tone"),
        "timing": parsed.get("timing", "evergreen"),
    }
    campaign_key = hashlib.sha256(
        json.dumps(key_source, sort_keys=True).encode()
    ).hexdigest()

    # ── Generate human-readable slug ─────────────────────────────────────────
    def _slug(text: str, max_len: int = 25) -> str:
        return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[
            :max_len
        ]

    obj_slug = _slug(parsed.get("objective", "campaign"))
    ind_slug = _slug((parsed.get("industry") or [""])[0])
    reg_slug = (parsed.get("region") or [""])[0].lower()[:3]
    year = str(datetime.now().year)
    campaign_slug = f"{obj_slug}-{ind_slug}-{reg_slug}-{year}".strip("-")
    campaign_slug = re.sub(r"-{2,}", "-", campaign_slug)

    parsed["campaign_key"] = campaign_key
    parsed["campaign_slug"] = campaign_slug

    # ── Ensure email_cadence has required fields ──────────────────────────────
    for i, step in enumerate(parsed.get("email_cadence") or [], start=1):
        step.setdefault("step_number", i)
        step.setdefault("delay_days", 0)

    logger.info(
        "Parsed brief → slug='%s' key='%s...'", campaign_slug, campaign_key[:8]
    )
    return parsed
