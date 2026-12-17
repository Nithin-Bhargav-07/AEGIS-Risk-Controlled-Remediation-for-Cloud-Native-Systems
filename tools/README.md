# Tools

This folder contains the 4 **action tools** — the things the system does in the real world at the end of an incident. These are not investigation tools (those live in `agents/k8s_tools.py`). These are notification and record-keeping tools that fire once the DecisionAgent has made its call.

```
tools/
├── incident_ticket_tool.py   ← always runs — updates the DB record
├── email_tool.py             ← SEV-0/1/2 — sends HTML alert via SendGrid
├── slack_tool.py             ← SEV-0/1   — posts Block Kit message to Slack
└── notion_tool.py            ← SEV-0/1/2/3 — creates post-mortem page in Notion
```

---

## Who Calls Them and When

Only one agent ever touches these tools: **ToolExecutionAgent** (`agents/tool_execution_agent.py`), step 8 of the 10-agent pipeline.

The list of which tools to run (`tools_to_execute`) is decided one step earlier by **DecisionAgent** using a hard severity routing table:

```python
TOOL_ROUTING_FLOOR = {
    "SEV-0": ["email", "slack", "notion", "incident_ticket"],  # all 4
    "SEV-1": ["email", "slack", "notion", "incident_ticket"],  # all 4
    "SEV-2": ["email",          "notion", "incident_ticket"],  # no Slack
    "SEV-3": [                  "notion", "incident_ticket"],  # no email, no Slack
    "SEV-4": [                            "incident_ticket"],  # DB update only
}
```

There is also a hard ceiling — SEV-3 can never run Slack even if the LLM tries to add it. SEV-4 is locked to `incident_ticket` only. These constraints are enforced in Python, not by the LLM.

---

## Each Tool in Detail

### `incident_ticket_tool.py` — Always Runs, No Credentials Needed

**What it does:** UPDATEs the existing row in the `incidents` table with the final AI diagnosis.

```sql
UPDATE incidents
SET severity          = :severity,
    root_cause        = :root_cause,
    remediation_taken = CAST(:remediation AS jsonb),
    agent_reasoning   = :reasoning,
    status            = 'active',
    updated_at        = NOW()
WHERE incident_id     = :incident_id
```

Note: this is an UPDATE not an INSERT — the simulator already inserted the row when the incident was created. This tool fills in the AI's findings.

**Retry:** 3 attempts, exponential backoff (1s → 2s → 4s) via `tenacity`.

---

### `email_tool.py` — SEV-0 / 1 / 2

**What it does:** Sends a colour-coded HTML alert email via SendGrid to the on-call team.

Each severity maps to a border colour in the HTML template:

| Severity | Colour |
|---|---|
| SEV-0 | Red `#FF0000` |
| SEV-1 | Orange `#FF6600` |
| SEV-2 | Amber `#FFAA00` |
| SEV-3 | Blue `#0099FF` |
| SEV-4 | Green `#00CC00` |

The email body includes: incident ID, cluster, root cause, top 5 immediate actions with risk levels, escalation flag, and agent confidence score.

**Credential guard:** If `SENDGRID_API_KEY` is not set, returns `{"status": "skipped"}` immediately — no crash, no pipeline interruption.

**Retry:** 3 attempts, exponential backoff (2s → 4s → 8s).

---

### `slack_tool.py` — SEV-0 / 1 Only

**What it does:** Posts a Slack Block Kit message to `#k8s-incidents` (or the configured channel).

Block Kit produces structured formatted cards in Slack rather than plain text:

```
🔴 *SEV-0* incident on `payment-prod` — `INC-abc123`
Incident:   INC-abc123
Severity:   SEV-0
Cluster:    payment-prod
Root Cause: Memory limit exceeded — OOM killer fired
Top Action: Scale up memory limits to 2Gi
```

**Credential guard:** If `SLACK_BOT_TOKEN` is not set, returns `{"status": "skipped"}`.

**Retry:** 3 attempts, exponential backoff (2s → 4s → 8s).

---

### `notion_tool.py` — SEV-0 / 1 / 2 / 3

**What it does:** Creates a structured incident page in a Notion database — an automated post-mortem entry.

Each page contains:
- **Title** — severity emoji + incident ID + cluster (`🔴 INC-abc123 — payment-prod`)
- **Properties** — Incident ID, Cluster, Severity, Status, Created At
- **Body** — Root Cause paragraph + Immediate Actions list with priority, risk level, and estimated resolution time

**Credential guard:** Needs both `NOTION_API_KEY` and `NOTION_INCIDENT_DATABASE_ID`. If either is missing, returns `{"status": "skipped"}`.

**Retry:** 3 attempts, exponential backoff (2s → 4s → 8s).

---

## How ToolExecutionAgent Runs Them

All tools in `tools_to_execute` run **sequentially**, each fully isolated:

```python
for tool_name in tools_to_execute:
    tool = self._registry.get(tool_name)
    payload = self._build_payload(tool_name, ...)
    try:
        result = await tool.execute(payload)
        tools_executed.append({"tool": tool_name, "status": "success", "result": result})
    except Exception as e:
        tools_executed.append({"tool": tool_name, "status": "failed", "error": str(e)})
        # continues to next tool — one failure does not stop the rest
```

If Slack fails, email still runs. If Notion is unconfigured and skips, the incident ticket still updates. Each result (success, failed, or skipped) is recorded in `tools_executed` and stored in the DB.

---

## Complete Flow

```
DecisionAgent
    → decides tools_to_execute = ["email", "slack", "notion", "incident_ticket"]
    ↓
ToolExecutionAgent
    → email_tool.execute()            → HTML email via SendGrid
    → slack_tool.execute()            → Block Kit card to Slack
    → notion_tool.execute()           → post-mortem page in Notion
    → incident_ticket_tool.execute()  → UPDATE incidents table in PostgreSQL
    → returns tools_executed[] with status of each
```

---

## Setting Up Notion

### Step 1 — Create a Notion Integration

1. Go to [notion.so/my-integrations](https://www.notion.so/my-integrations)
2. Click **New integration**
3. Give it a name — e.g. `AEGIS`
4. Select your workspace
5. Under **Capabilities**, enable: Read content, Update content, Insert content
6. Click **Save**
7. Copy the **Internal Integration Token** — this is your `NOTION_API_KEY`

### Step 2 — Create a Notion Database

Create a new full-page database in Notion and add these properties:

| Property Name | Property Type |
|---|---|
| `Name` | Title (default) |
| `Incident ID` | Text |
| `Cluster` | Select |
| `Severity` | Select — options: SEV-0, SEV-1, SEV-2, SEV-3, SEV-4 |
| `Status` | Select — options: Open, Resolved, Investigating |
| `Created At` | Date |

### Step 3 — Connect the Integration to the Database

1. Open the database page in Notion
2. Click `...` (top right) → **Connections** → **Add connections**
3. Search for your integration name and add it

Without this step the API returns a 404 even with a valid key.

### Step 4 — Get the Database ID

The database ID is in the URL when you open the database:

```
https://www.notion.so/your-workspace/DATABASE_ID?v=...
                                     ^^^^^^^^^^^^
```

Copy the 32-character string before the `?v=`.

### Step 5 — Add to `.env`

```bash
NOTION_API_KEY=secret_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
NOTION_INCIDENT_DATABASE_ID=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

### Step 6 — Restart the Stack

```bash
docker compose down
docker compose up -d
```

### Step 7 — Test It

Trigger a SEV-0 or SEV-1 incident:

```bash
curl -X POST http://localhost:8000/api/v1/incidents/trigger \
  -H "Content-Type: application/json" \
  -d '{"cluster": "payment-prod", "incident_type": "CrashLoopBackOff"}'
```

Confirm it fired in the logs:

```bash
docker compose logs -f api | grep notion
# Expected: notion_tool.created with a page_id
```

A new page will appear in your Notion database within seconds.

---

## Setting Up Slack

### Step 1 — Create a Slack App

1. Go to [api.slack.com/apps](https://api.slack.com/apps) → **Create New App** → **From scratch**
2. Name it `AEGIS`, select your workspace

### Step 2 — Add Bot Permissions

1. Go to **OAuth & Permissions** → **Scopes** → **Bot Token Scopes**
2. Add: `chat:write`, `chat:write.public`

### Step 3 — Install the App

1. Click **Install to Workspace** → Allow
2. Copy the **Bot User OAuth Token** — this is your `SLACK_BOT_TOKEN`

### Step 4 — Add to `.env`

```bash
SLACK_BOT_TOKEN=xoxb-xxxxxxxxxxxx-xxxxxxxxxxxx-xxxxxxxxxxxxxxxxxxxxxxxx
SLACK_ALERT_CHANNEL=#k8s-incidents
```

### Step 5 — Restart and Test

```bash
docker compose down && docker compose up -d

curl -X POST http://localhost:8000/api/v1/incidents/trigger \
  -H "Content-Type: application/json" \
  -d '{"cluster": "payment-prod", "incident_type": "CrashLoopBackOff"}'
```

---

## Setting Up Email (SendGrid)

### Step 1 — Create a SendGrid Account

Sign up at [sendgrid.com](https://sendgrid.com) (free tier allows 100 emails/day).

### Step 2 — Create an API Key

1. Go to **Settings** → **API Keys** → **Create API Key**
2. Select **Restricted Access** → enable **Mail Send**
3. Copy the key — shown only once

### Step 3 — Verify a Sender

1. Go to **Settings** → **Sender Authentication**
2. Verify the email address you want to send from

### Step 4 — Add to `.env`

```bash
SENDGRID_API_KEY=SG.xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
ALERT_EMAIL_FROM=alerts@yourdomain.com
ALERT_EMAIL_TO=oncall@yourdomain.com
```

### Step 5 — Restart and Test

```bash
docker compose down && docker compose up -d

curl -X POST http://localhost:8000/api/v1/incidents/trigger \
  -H "Content-Type: application/json" \
  -d '{"cluster": "payment-prod", "incident_type": "CrashLoopBackOff"}'
```

Check logs:

```bash
docker compose logs -f api | grep email
# Expected: email_tool.sent with status_code 202
```
