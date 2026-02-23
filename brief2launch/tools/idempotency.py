"""Tool 2 — Idempotency store backed by a local JSON file."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

_STORE_PATH = Path(__file__).parent.parent / "campaign_store.json"


def _load() -> dict:
    if _STORE_PATH.exists():
        try:
            return json.loads(_STORE_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("campaign_store.json is corrupt — starting fresh")
    return {}


def _save(store: dict) -> None:
    _STORE_PATH.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")


def check_idempotency(campaign_key: str) -> dict:
    """Check whether a campaign with this key has already been created in HubSpot.

    Args:
        campaign_key: The SHA-256 hash that uniquely identifies a normalised brief.

    Returns:
        {"exists": True, "record": <CampaignRecord dict>} if found, else
        {"exists": False}.
    """
    store = _load()
    if campaign_key in store:
        logger.info("Idempotency hit for key %s...", campaign_key[:8])
        return {"exists": True, "record": store[campaign_key]}
    logger.info("No existing campaign for key %s...", campaign_key[:8])
    return {"exists": False}


def save_campaign_record(
    campaign_key: str,
    campaign_slug: str,
    list_id: str | None = None,
    workflow_id: str | None = None,
    email_ids: list[str] | None = None,
) -> dict:
    """Persist (or update) a campaign record in the local idempotency store.

    Args:
        campaign_key: SHA-256 hash of the normalised campaign brief.
        campaign_slug: Human-readable slug (e.g. "demo-booking-saas-us-2024").
        list_id: HubSpot contact list ID, if already created.
        workflow_id: HubSpot workflow ID, if already created.
        email_ids: Ordered list of HubSpot email draft IDs.

    Returns:
        The saved CampaignRecord as a plain dict.
    """
    store = _load()
    now = datetime.now(timezone.utc).isoformat()

    if campaign_key in store:
        record = store[campaign_key]
        record["updated_at"] = now
        if list_id is not None:
            record["list_id"] = list_id
        if workflow_id is not None:
            record["workflow_id"] = workflow_id
        if email_ids is not None:
            record["email_ids"] = email_ids
    else:
        record = {
            "campaign_key": campaign_key,
            "campaign_slug": campaign_slug,
            "list_id": list_id,
            "workflow_id": workflow_id,
            "email_ids": email_ids or [],
            "created_at": now,
            "updated_at": now,
        }
        store[campaign_key] = record

    _save(store)
    logger.info("Saved campaign record for '%s'", campaign_slug)
    return record
