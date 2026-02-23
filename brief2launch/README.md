# brief2launch

**Campaign Brief → HubSpot Automation Agent**

An autonomous agent built with [Google ADK](https://google.github.io/adk-docs/) that accepts a
natural-language campaign brief and automatically creates HubSpot audience lists, email draft
templates, and enrollment workflows — all in **DRAFT / OFF state** for human review before
activation.

---

## How It Works

```
You provide a brief  →  Agent parses & normalises it  →  Creates HubSpot assets in draft
       ↓
  Audience List (dynamic, named AUD_<slug>)
  Email Drafts  (one per cadence step, named EMAIL_<slug>_stepN)
  Workflow      (enrollment workflow, named WF_<slug>, always OFF)
       ↓
  Approval Pack markdown printed to console
       ↓
  You review → activate workflow manually
```

---

## Project Structure

```
brief2launch/
├── .env.example            ← Copy to .env and fill in secrets
├── pyproject.toml          ← uv project config (dependencies)
├── example_brief.txt       ← Example campaign brief for testing
├── main.py                 ← CLI entry point
├── agent.py                ← Google ADK agent + tool registration
├── tools/
│   ├── parse_brief.py      ← Tool 1: LLM-based brief parser
│   ├── idempotency.py      ← Tool 2: Local JSON idempotency store
│   ├── hubspot_lists.py    ← Tool 3: Create/update contact list
│   ├── email_generator.py  ← Tool 4: Generate copy + create email drafts
│   ├── hubspot_workflow.py ← Tool 5: Create/update enrollment workflow
│   └── approval_pack.py   ← Tool 6: Generate approval markdown
├── hubspot/
│   └── client.py           ← Thin HubSpot REST client (retry, error handling)
├── models/
│   └── campaign.py         ← Pydantic models (CampaignBrief, EmailStep, etc.)
└── campaign_store.json     ← Auto-created: idempotency store
```

---

## Setup

### 1. Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/getting-started/installation/) — `curl -LsSf https://astral.sh/uv/install.sh | sh`
- A HubSpot account with a [Private App](https://developers.hubspot.com/docs/api/private-apps)
- A [Google AI Studio API key](https://aistudio.google.com/app/apikey)

### 2. Install dependencies

```bash
cd brief2launch
uv sync
```

### 3. Configure environment

```bash
cp .env.example .env
# Edit .env and fill in:
#   HUBSPOT_API_KEY    — HubSpot Private App token
#   HUBSPOT_PORTAL_ID  — Your portal/account ID
#   GOOGLE_API_KEY     — Gemini API key
```

Your HubSpot Private App needs these scopes:
| Scope | Required for |
|-------|-------------|
| `crm.lists.read` + `crm.lists.write` | Creating audience lists |
| `marketing-email` (read + write) | Creating email drafts |
| `automation` (read + write) | Creating enrollment workflows |
| `crm.properties.read` | Validating contact properties |

---

## Running

```bash
# Using the example brief
uv run python main.py --brief-file example_brief.txt

# Inline brief
uv run python main.py --brief "Run a demo booking campaign targeting VP of Sales
  in SaaS companies in the US. Lead score > 40. 3 emails over 2 weeks. CTA: book a demo."

# Reads brief.txt if it exists and no --brief flag is given
uv run python main.py

# Verbose logging
uv run python main.py --brief-file example_brief.txt --verbose
```

### Alternative: ADK CLI

You can also use the ADK's built-in interactive runner from the **parent** directory:

```bash
cd ..   # go to google-adk/
adk run brief2launch
# Then type your brief at the prompt
```

---

## Example Campaign Brief

```
We want to run a demo booking campaign targeting VP of Sales and Sales Directors
in the SaaS industry, based in the US and Canada. Only include contacts with a
lead score above 40 who have visited our pricing page. Exclude existing customers,
competitor domains (competitor.com, rival.io), and internal emails (@ourcompany.com).
Send 3 emails over 2 weeks: email 1 immediately, email 2 after 5 days, email 3 after
9 days. CTA is to book a demo. Tone should be professional but conversational.
```

---

## What Gets Created in HubSpot

| Asset | Name pattern | State |
|-------|-------------|-------|
| Contact list | `AUD_<slug>` | Active (dynamic list) |
| Email drafts | `EMAIL_<slug>_stepN` | DRAFT |
| Workflow | `WF_<slug>` | **OFF** |

All assets link to your portal and are ready for inspection before you activate anything.

---

## Idempotency

On every run the agent writes a `campaign_store.json` file with the campaign key
(SHA-256 of the normalised brief) and HubSpot IDs. If you run the same brief again,
the agent switches to **UPDATE mode** and patches existing assets instead of creating
duplicates.

---

## How to Activate After Review

After the agent prints the Approval Pack:

1. Open the **Audience List** link and confirm the contact count and filter criteria.
2. Open each **Email Draft** link, review subject and body, and replace the `#`
   placeholder in the CTA button with the real landing page URL.
3. Open the **Workflow** link.
4. Click **"Turn on"** in the top-right corner and confirm.

> Contacts already in the list will begin enrolling immediately upon activation.

---

## Customisation

| What to change | Where |
|----------------|-------|
| Gemini model | `AGENT_MODEL` env var (default: `gemini-2.0-flash`) |
| Behavioral filter → HubSpot filter mapping | `tools/hubspot_lists.py` `_BEHAVIORAL_KEYWORDS` |
| Email HTML template | `tools/email_generator.py` `_EMAIL_PROMPT` |
| Workflow exit conditions | `tools/hubspot_workflow.py` `unenroll_filters` |
| Agent system instruction | `agent.py` `_SYSTEM_INSTRUCTION` |

---

## Troubleshooting

**`HubSpot API error 401`** — Check `HUBSPOT_API_KEY` and that your Private App has
the required scopes.

**`HubSpot API error 400` on list creation** — The v1 list filter format may need
adjustment for your specific filter types. Check `tools/hubspot_lists.py` and the
[HubSpot Lists API docs](https://developers.hubspot.com/docs/api/crm/lists).

**`HubSpot API error 400` on workflow creation** — The Automation v4 API schema
changes frequently. Check `tools/hubspot_workflow.py` against the
[HubSpot Workflows API docs](https://developers.hubspot.com/docs/api/automation/workflows).

**`LLM parse failed`** — Ensure `GOOGLE_API_KEY` is valid and the Gemini API is
accessible. Try `--verbose` for detailed logs.
