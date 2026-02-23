"""Tool 4 — Generate personalised email copy and create HubSpot email drafts."""
from __future__ import annotations

import json
import logging
import os
import re

from google import genai

from hubspot.client import HubSpotClient, HubSpotError

from tools.utils import safe_loads

logger = logging.getLogger(__name__)

_EMAIL_PROMPT = """\
You are an expert B2B email copywriter. Write one marketing email for the campaign below.
Return ONLY a JSON object — no markdown fences, no prose.

Campaign details:
  Objective  : {objective}
  Industry   : {industry}
  Audience   : {job_titles}
  CTA        : {cta}
  Tone       : {tone}
  Step       : {step_number} of {total_steps}
  Delay      : sent {delay_days} day(s) after campaign start

JSON fields to return:
  "subject"   : A compelling, personalised subject line.
                Must contain the HubSpot token {{{{contact.firstname|default:"there"}}}}.
  "body_html" : A complete, self-contained HTML email body.
                Requirements:
                  - Open with: <p>Hi {{{{contact.firstname|default:"there"}}}},</p>
                  - 2-3 sentences of value prop focused on the objective
                  - One clear CTA button:
                    <a href="#" style="display:inline-block;padding:12px 24px;
                    background:#0073e6;color:#fff;text-decoration:none;
                    border-radius:4px;font-weight:bold;">{cta}</a>
                  - Closing signature line
                  - Footer: <p style="font-size:11px;color:#888;">
                    <a href="{{{{unsubscribeLink}}}}">Unsubscribe</a></p>
                  - Keep total body under 300 words
"""


def _call_llm(prompt: str) -> dict:
    """Call Gemini and parse the JSON response."""
    api_key = os.environ.get("GOOGLE_API_KEY")
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model="gemini-3.1-pro-preview",
        contents=prompt,
    )
    text = response.text.strip()
    text = re.sub(r"^```[a-z]*\n?", "", text)
    text = re.sub(r"\n?```$", "", text)
    return json.loads(text)


def generate_emails(campaign_brief_json: str) -> dict:
    """Generate email copy and create HubSpot email drafts for every cadence step.

    For each step in email_cadence the function:
      1. Calls Gemini to write a subject line + HTML body.
      2. POSTs a DRAFT email to /marketing/v3/emails in HubSpot.

    Args:
        campaign_brief_json: JSON-encoded CampaignBrief dict containing email_cadence,
                             objective, cta, tone, job_titles, and industry.

    Returns:
        {"emails": [{"step_number", "email_id", "subject", "snippet",
                     "hubspot_url", "delay_days"}, ...]}
    """
    campaign_brief = safe_loads(campaign_brief_json, {})
    portal_id = os.environ.get("HUBSPOT_PORTAL_ID", "")
    slug = campaign_brief.get("campaign_slug", "campaign")
    cadence = campaign_brief.get("email_cadence") or []
    total_steps = len(cadence)

    client = HubSpotClient()
    results: list[dict] = []

    for step in cadence:
        step_num = step.get("step_number", 1)
        delay_days = step.get("delay_days", 0)

        # ── 1. Generate copy via LLM ─────────────────────────────────────────
        prompt = _EMAIL_PROMPT.format(
            objective=campaign_brief.get("objective", ""),
            industry=", ".join(campaign_brief.get("industry") or []),
            job_titles=", ".join(campaign_brief.get("job_titles") or []),
            cta=campaign_brief.get("cta", "Learn more"),
            tone=campaign_brief.get("tone") or "professional",
            step_number=step_num,
            total_steps=total_steps,
            delay_days=delay_days,
        )

        try:
            content = _call_llm(prompt)
            subject: str = content.get("subject", f"[Step {step_num}] {campaign_brief.get('cta', '')}")
            body_html: str = content.get("body_html", "")
        except Exception as exc:
            logger.error("LLM email generation failed for step %d: %s", step_num, exc)
            subject = f"[Step {step_num}] {campaign_brief.get('cta', 'Follow up')}"
            body_html = (
                "<p>Hi {{contact.firstname|default:\"there\"}},</p>"
                f"<p>This is step {step_num} of your campaign.</p>"
                f"<p><a href=\"#\">{campaign_brief.get('cta', 'Learn more')}</a></p>"
                "<p style=\"font-size:11px;color:#888;\">"
                "<a href=\"{{unsubscribeLink}}\">Unsubscribe</a></p>"
            )

        # ── 2. Create HubSpot email draft ────────────────────────────────────
        email_name = f"EMAIL_{slug}_step{step_num}"
        email_id = ""
        hubspot_url = ""

        # Plain-text version for HubSpot (strips HTML tags)
        plain_text = re.sub(r"<[^>]+>", "", body_html).strip()

        # v3 Marketing Emails API: set content.body directly.
        # templateId / templatePath only work with HubSpot's built-in DnD templates
        # (@hubspot/email/dnd/...), not with custom coded Design Manager templates.
        try:
            hs_resp = client.post(
                "/marketing/v3/emails",
                body={
                    "name": email_name,
                    "subject": subject,
                    "content": {
                        "plainTextVersion": plain_text,
                        "body": body_html,
                    },
                    "state": "DRAFT",
                },
            )
            email_id = str(hs_resp.get("id", ""))
            hubspot_url = (
                f"https://app.hubspot.com/email/{portal_id}/edit/{email_id}"
            )
            logger.info("Created email draft '%s' id=%s", email_name, email_id)
        except HubSpotError as exc:
            logger.error(
                "Failed to create HubSpot email draft for step %d: %s", step_num, exc
            )

        # Strip tags for preview snippet
        snippet = re.sub(r"<[^>]+>", "", body_html)[:120].strip()

        results.append(
            {
                "step_number": step_num,
                "email_id": email_id,
                "subject": subject,
                "body_html": body_html,
                "snippet": snippet,
                "hubspot_url": hubspot_url,
                "delay_days": delay_days,
            }
        )

    client.close()
    return {"emails": results}
