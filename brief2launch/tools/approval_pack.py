"""Tool 6 — Generate a markdown + structured approval document for human review."""
from __future__ import annotations

import logging
import os

from tools.utils import safe_loads as _safe_loads

logger = logging.getLogger(__name__)


def generate_approval_pack(
    campaign_brief_json: str,
    list_result_json: str,
    email_results_json: str,
    workflow_result_json: str,
    list_id: str = "",
    workflow_id: str = "",
) -> dict:
    """Build a full campaign approval document in markdown and structured dict form.

    Summarises every HubSpot asset created, provides deep links, and gives
    step-by-step instructions for activating the workflow after review.

    Args:
        campaign_brief_json: JSON-encoded CampaignBrief dict.
        list_result_json: JSON-encoded return value of create_or_update_list.
        email_results_json: JSON-encoded return value of generate_emails (contains "emails" list).
        workflow_result_json: JSON-encoded return value of create_or_update_workflow.

    Returns:
        {"markdown": str, "structured": dict}
    """
    campaign_brief = _safe_loads(campaign_brief_json, {})
    list_result = _safe_loads(list_result_json, {"error": "could not parse result"})
    email_results = _safe_loads(email_results_json, {"emails": []})
    workflow_result = _safe_loads(workflow_result_json, {"error": "could not parse result"})
    portal_id = os.environ.get("HUBSPOT_PORTAL_ID", "")
    slug = campaign_brief.get("campaign_slug", "campaign")
    key_preview = (campaign_brief.get("campaign_key") or "")[:16] + "..."

    logger.info(
        "generate_approval_pack inputs — list_id_param=%r workflow_id_param=%r "
        "list_result_keys=%s workflow_result_keys=%s emails_count=%s",
        list_id, workflow_id, list(list_result.keys()), list(workflow_result.keys()),
        len(email_results.get("emails") or []),
    )

    emails: list[dict] = email_results.get("emails") or []
    # Prefer explicit params (more reliable from LLM calls) over parsed JSON values
    list_id = list_id or list_result.get("list_id") or "N/A"
    workflow_id = workflow_id or workflow_result.get("workflow_id") or "N/A"
    list_name = list_result.get("list_name") or "N/A"
    workflow_name = workflow_result.get("workflow_name") or "N/A"
    contact_count = list_result.get("contact_count", 0)

    # ── Audience filter summary ───────────────────────────────────────────────
    filter_lines: list[str] = []
    if campaign_brief.get("industry"):
        filter_lines.append(f"- **Industry**: {', '.join(campaign_brief['industry'])}")
    if campaign_brief.get("region"):
        filter_lines.append(f"- **Region/Country**: {', '.join(campaign_brief['region'])}")
    if campaign_brief.get("job_titles"):
        filter_lines.append(f"- **Job Titles**: {', '.join(campaign_brief['job_titles'])}")
    if campaign_brief.get("lifecycle_stage"):
        filter_lines.append(f"- **Lifecycle Stage**: `{campaign_brief['lifecycle_stage']}`")
    if campaign_brief.get("lead_score_threshold"):
        filter_lines.append(
            f"- **Lead Score**: ≥ {campaign_brief['lead_score_threshold']}"
        )
    for bf in campaign_brief.get("behavioral_filters") or []:
        filter_lines.append(f"- **Behavioral**: {bf}")

    filters_md = "\n".join(filter_lines) if filter_lines else "_No filters applied_"

    exclusion_lines = [
        f"- {e}" for e in (campaign_brief.get("exclusions") or [])
    ]
    exclusions_md = "\n".join(exclusion_lines) if exclusion_lines else "_No exclusions_"

    # ── Email sequence section ────────────────────────────────────────────────
    email_sections: list[str] = []
    for email in emails:
        draft_link = email.get("hubspot_url", "")
        link_md = f"[Open Draft]({draft_link})" if draft_link else "_Not created_"
        body_html = email.get("body_html", "")
        html_block = (
            f"\n> **To load this body into HubSpot:** open the draft → Actions → Edit Source HTML → paste the HTML below.\n\n"
            f"<details open>\n"
            f"<summary>📋 Email body HTML (click to collapse)</summary>\n\n"
            f"```html\n{body_html}\n```\n\n"
            f"</details>\n"
        ) if body_html else ""
        email_sections.append(
            f"### Step {email['step_number']} "
            f"(Day {email['delay_days']})\n"
            f"- **Subject**: {email['subject']}\n"
            f"- **Preview**: _{email['snippet']}_\n"
            f"- **Draft**: {link_md} _(opens with default template — HTML body must be pasted manually)_\n"
            f"{html_block}"
        )
    email_sequence_md = "\n".join(email_sections) if email_sections else "_No emails generated_"

    # ── Email deep links ──────────────────────────────────────────────────────
    email_links_md = "\n".join(
        f"- **Email Step {e['step_number']}**: "
        f"[{e['subject'][:60]}]({e['hubspot_url']})"
        for e in emails
        if e.get("hubspot_url")
    )

    # ── Errors / warnings section ─────────────────────────────────────────────
    errors: list[str] = []
    if list_result.get("error"):
        errors.append(f"- **List creation failed**: {list_result['error']}")
    if workflow_result.get("error"):
        errors.append(f"- **Workflow creation failed**: {workflow_result['error']}")
    failed_emails = [e for e in emails if not e.get("email_id")]
    if failed_emails:
        steps = ", ".join(str(e["step_number"]) for e in failed_emails)
        errors.append(f"- **Email draft creation failed for steps**: {steps}")

    errors_md = "\n".join(errors) if errors else "_All assets created successfully._"

    # ── Assemble full markdown ────────────────────────────────────────────────
    markdown = f"""# Campaign Approval Pack — `{slug}`

> **Status: PENDING REVIEW** — All assets are in DRAFT / OFF state.
> No emails will send and no contacts will enroll until you manually activate the workflow.

---

## Campaign Overview

| Field | Value |
|-------|-------|
| **Objective** | {campaign_brief.get("objective", "N/A")} |
| **CTA** | {campaign_brief.get("cta", "N/A")} |
| **Timing** | {campaign_brief.get("timing", "evergreen")} |
| **Tone** | {campaign_brief.get("tone") or "Not specified"} |
| **Slug** | `{slug}` |
| **Key** | `{key_preview}` |

---

## Audience Summary

**Estimated Contacts**: {contact_count:,}
**List Name**: `{list_name}`

### Filter Criteria
{filters_md}

### Exclusions Applied
{exclusions_md}

---

## Email Sequence ({len(emails)} emails)

{email_sequence_md}
---

## Workflow Configuration

| Field | Value |
|-------|-------|
| **Name** | `{workflow_name}` |
| **Trigger** | Member of list `{list_id}` |
| **Total Actions** | {workflow_result.get("step_count", 0)} |
| **Re-enrollment** | Disabled |
| **Status** | **OFF — requires manual activation** |
| **Exit: became customer** | lifecyclestage = customer |
| **Exit: booked meeting** | hs_meetings_booked_count ≥ 1 |
| **Exit: score dropped** | hubspotscore < {campaign_brief.get("lead_score_threshold", "N/A")} |

---

## HubSpot Deep Links

- **Audience List**: [{list_name}](https://app.hubspot.com/contacts/{portal_id}/objectLists/{list_id}/filters)
- **Workflow**: [{workflow_name}](https://app.hubspot.com/workflows/{portal_id}/flow/{workflow_id}/edit)
{email_links_md}

---

## Activation Instructions

> Review all assets via the links above before proceeding.

1. Click the **Audience List** link above and verify the estimated contact count and filter logic.
2. For each email step below:
   a. Click the **Draft** link — HubSpot will open the email in its default editor view.
      _The editor shows a generic template; the AI-generated body is NOT visible here._
   b. In the HubSpot email editor click **Actions → Edit Source HTML**.
   c. Select all existing HTML and replace it by pasting the HTML from the
      **📋 Email body HTML** block shown below each step in this document.
   d. Replace the `#` CTA href placeholder with the real landing page URL.
   e. Click **Save**.
3. Click the **Workflow** link to open the workflow editor.
4. In the top-right corner, click **"Turn on"**.
5. Confirm activation in the dialog box.

> **Reminder**: Once turned on, contacts currently in the audience list will begin
> enrolling immediately. Contacts who join the list later will auto-enroll.

---

## Asset Creation Status

{errors_md}

---

_Generated by **brief2launch** — powered by Google ADK + Gemini_
"""

    # ── Structured dict (for programmatic consumption) ────────────────────────
    structured = {
        "campaign": {
            "objective": campaign_brief.get("objective"),
            "slug": slug,
            "key": key_preview,
            "cta": campaign_brief.get("cta"),
            "timing": campaign_brief.get("timing"),
            "tone": campaign_brief.get("tone"),
        },
        "audience": {
            "list_id": list_id,
            "list_name": list_name,
            "contact_count": contact_count,
            "filters": {
                "industry": campaign_brief.get("industry"),
                "region": campaign_brief.get("region"),
                "job_titles": campaign_brief.get("job_titles"),
                "lifecycle_stage": campaign_brief.get("lifecycle_stage"),
                "lead_score_threshold": campaign_brief.get("lead_score_threshold"),
                "behavioral_filters": campaign_brief.get("behavioral_filters"),
                "exclusions": campaign_brief.get("exclusions"),
            },
            "hubspot_url": list_result.get("hubspot_url"),
        },
        "emails": emails,
        "workflow": {
            "workflow_id": workflow_id,
            "workflow_name": workflow_name,
            "step_count": workflow_result.get("step_count", 0),
            "enabled": False,
            "hubspot_url": workflow_result.get("hubspot_url"),
        },
        "status": {
            "errors": errors,
            "all_ok": len(errors) == 0,
        },
    }

    return {"markdown": markdown, "structured": structured}
