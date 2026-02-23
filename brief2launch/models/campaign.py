from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class EmailStep(BaseModel):
    step_number: int
    delay_days: int
    subject: str | None = None
    body_html: str | None = None
    hubspot_email_id: str | None = None


class CampaignBrief(BaseModel):
    # ── Core identity ────────────────────────────────────────────────────────
    objective: str
    cta: str
    tone: str | None = None
    timing: Literal["send_now", "evergreen"] = "evergreen"
    campaign_key: str
    campaign_slug: str

    # ── Audience — standard HubSpot properties ───────────────────────────────
    industry: list[str] = Field(default_factory=list)
    region: list[str] = Field(default_factory=list)        # ISO country codes → "country"
    job_titles: list[str] = Field(default_factory=list)    # → "jobtitle"

    # Lifecycle: supports single value OR a list of values (OR logic in list filter)
    lifecycle_stage: str = "lead"                          # kept for backward compat
    lifecycle_stages: list[str] = Field(default_factory=list)  # preferred; OR between stages

    lead_score_threshold: int | None = None                # hubspotscore >= N
    lead_score_max: int | None = None                      # hubspotscore <= N (for upsell)

    # ── Audience — custom properties from your CSV ───────────────────────────
    segment: list[str] = Field(default_factory=list)       # e.g. ["B2C_Gaming","B2B_SMB"]
    is_b2b: bool | None = None                             # custom boolean
    reddit_user: bool | None = None                        # custom boolean
    opted_in_email: bool | None = None                     # inverted → hs_email_optout

    # ── Company size (numberofemployees) ─────────────────────────────────────
    company_size_min: int | None = None                    # e.g. 1000 for "enterprise"
    company_size_max: int | None = None                    # e.g. 200 for "SMB"

    # ── Date-based filters ───────────────────────────────────────────────────
    inactive_days_min: int | None = None   # last_activity_date older than N days ago
    created_within_days: int | None = None # createdate within last N days

    # ── Deal value (custom property deal_value_usd) ──────────────────────────
    deal_value_min: float | None = None
    deal_value_max: float | None = None

    # ── Behavioral & exclusions ──────────────────────────────────────────────
    behavioral_filters: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)

    # ── Email sequence ────────────────────────────────────────────────────────
    email_cadence: list[EmailStep] = Field(default_factory=list)


class CampaignRecord(BaseModel):
    campaign_key: str
    campaign_slug: str
    list_id: str | None = None
    workflow_id: str | None = None
    email_ids: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str
