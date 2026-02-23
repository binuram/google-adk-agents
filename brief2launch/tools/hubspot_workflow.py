"""Tool 5 — Create or update a HubSpot enrollment workflow (always OFF/draft)."""
from __future__ import annotations

import logging
import os

from hubspot.client import HubSpotClient, HubSpotError

from tools.utils import safe_loads

logger = logging.getLogger(__name__)

_MS_PER_DAY = 24 * 60 * 60 * 1000  # milliseconds in one day


def _send_email_action(email_id: str) -> dict:
    return {
        "type": "SEND_EMAIL",
        "filters": [],
        "emailId": email_id,
    }


def _delay_action(days: int) -> dict:
    return {
        "type": "DELAY",
        "delayMillis": days * _MS_PER_DAY,
        "filters": [],
    }


def create_or_update_workflow(
    campaign_brief_json: str,
    list_id: str,
    email_ids: list[str],
    existing_workflow_id: str | None = None,
) -> dict:
    """Create or update a HubSpot workflow that enrolls list members and sends emails.

    The workflow is ALWAYS created/updated in disabled (enabled=false) state so
    humans can review before activation.

    Actions are built dynamically from email_cadence:
      SEND_EMAIL(step1) → DELAY(gap1) → SEND_EMAIL(step2) → DELAY(gap2) → …

    Unenrollment conditions must be configured manually in HubSpot — the v4
    Automation API uses a different filter schema from v1/v3 property filters.

    Args:
        campaign_brief_json: JSON-encoded CampaignBrief dict.
        list_id: HubSpot contact list ID used as enrollment trigger.
        email_ids: Ordered list of HubSpot email IDs corresponding to cadence steps.
        existing_workflow_id: Update this workflow instead of creating a new one.

    Returns:
        Dict with workflow_id, workflow_name, step_count, enabled (always False),
        and hubspot_url. Returns {"error": ..., "enabled": False, ...} on failure.
    """
    campaign_brief = safe_loads(campaign_brief_json, {})
    portal_id = os.environ.get("HUBSPOT_PORTAL_ID", "")
    slug = campaign_brief.get("campaign_slug", "campaign")
    workflow_name = f"WF_{slug}"
    cadence = campaign_brief.get("email_cadence") or []

    # Guard: list_id must be a real ID, not None/empty
    if not list_id or str(list_id).lower() in ("none", "null", ""):
        logger.error("Workflow requires a valid list_id; got: %r", list_id)
        return {
            "error": "list_id is required to create a workflow but was not provided. "
                     "The list creation step likely failed — check the list error above.",
            "workflow_id": None,
            "workflow_name": workflow_name,
            "step_count": 0,
            "enabled": False,
            "hubspot_url": "",
        }

    # ── Build action sequence ─────────────────────────────────────────────────
    actions: list[dict] = []
    for i, step in enumerate(cadence):
        if i < len(email_ids) and email_ids[i]:
            actions.append(_send_email_action(email_ids[i]))

        # Add delay between this step and the next
        if i < len(cadence) - 1:
            current_delay = step.get("delay_days", 0)
            next_delay = cadence[i + 1].get("delay_days", 0)
            gap = next_delay - current_delay
            if gap > 0:
                actions.append(_delay_action(gap))

    # ── Full workflow payload (Automation v4 schema) ──────────────────────────
    # Note: unenrollmentCriteria omitted — the v4 API uses a different filter
    # schema from v1/v3 ("type":"PROPERTY" is not valid).  Configure unenrollment
    # rules (e.g. lifecycle = customer, meeting booked) manually in HubSpot.
    payload = {
        "name": workflow_name,
        "type": "CONTACT",
        "enabled": False,  # ALWAYS off — human must activate
        "enrollmentCriteria": {
            "shouldReEnroll": False,
            "filterBranches": [
                {
                    "filterBranchType": "OR",
                    "type": "OR",           # required by v4 Automation API
                    "filters": [
                        {
                            "type": "IN_LIST",
                            "listId": str(list_id),
                        }
                    ],
                    "filterBranches": [],
                }
            ],
        },
        "actions": actions,
    }

    client = HubSpotClient()
    workflow_id = ""
    try:
        if existing_workflow_id:
            client.patch(f"/automation/v4/flows/{existing_workflow_id}", body=payload)
            workflow_id = str(existing_workflow_id)
            logger.info("Updated workflow %s (%s)", workflow_id, workflow_name)
        else:
            resp = client.post("/automation/v4/flows", body=payload)
            # v4 API may return 'id' or 'flowId' — try both
            workflow_id = str(resp.get("id") or resp.get("flowId") or "")
            logger.info(
                "Created workflow '%s' id=%s resp_keys=%s",
                workflow_name, workflow_id, list(resp.keys()),
            )
    except HubSpotError as exc:
        logger.error("Workflow operation failed: %s", exc)
        return {
            "error": str(exc),
            "workflow_id": None,
            "workflow_name": workflow_name,
            "step_count": len(actions),
            "enabled": False,
            "hubspot_url": "",
        }
    finally:
        client.close()

    hubspot_url = (
        f"https://app.hubspot.com/workflows/{portal_id}/flow/{workflow_id}/edit"
    )
    return {
        "workflow_id": workflow_id,
        "workflow_name": workflow_name,
        "step_count": len(actions),
        "enabled": False,
        "hubspot_url": hubspot_url,
    }
