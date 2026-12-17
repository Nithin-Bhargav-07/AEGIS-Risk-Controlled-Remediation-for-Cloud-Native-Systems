"""
Notion MCP Tool — creates incident management pages in Notion database.

Input schema:
  title: str
  incident_id: str
  cluster: str
  severity: str
  root_cause: str
  actions: list[dict]
  status: str

Retry: 3 attempts with exponential backoff
"""
from __future__ import annotations

import structlog
from datetime import datetime, timezone
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import settings

logger = structlog.get_logger(__name__)

SEV_EMOJI = {"SEV-0": "🔴", "SEV-1": "🟠", "SEV-2": "🟡", "SEV-3": "🔵", "SEV-4": "🟢"}


class NotionMCPTool:
    """Creates incident pages in a Notion database."""

    def __init__(self):
        self.api_key = settings.notion_api_key
        self.database_id = settings.notion_incident_database_id

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def execute(self, payload: dict) -> dict:
        if not self.api_key or not self.database_id:
            logger.warning("notion_tool.skipped", reason="Notion API not configured")
            return {"status": "skipped", "reason": "NOTION_API_KEY or DATABASE_ID not configured"}

        severity = payload.get("severity", "SEV-3")
        emoji = SEV_EMOJI.get(severity, "⚪")
        title = f"{emoji} {payload.get('title', 'Incident')}"

        actions = payload.get("actions", [])
        actions_md = "\n".join([
            f"**[{a.get('priority','?')}]** {a.get('action','')} _(risk: {a.get('risk_level','?')}, ~{a.get('estimated_resolution_time_minutes','?')}min)_"
            for a in actions[:5]
        ])

        try:
            from notion_client import AsyncClient

            notion = AsyncClient(auth=self.api_key)
            page = await notion.pages.create(
                parent={"database_id": self.database_id},
                properties={
                    "Name": {"title": [{"text": {"content": title}}]},
                    "Incident ID": {"rich_text": [{"text": {"content": payload.get("incident_id", "")}}]},
                    "Cluster": {"select": {"name": payload.get("cluster", "unknown")}},
                    "Severity": {"select": {"name": severity}},
                    "Status": {"select": {"name": payload.get("status", "Open").title()}},
                    "Created At": {"date": {"start": datetime.now(timezone.utc).isoformat()}},
                },
                children=[
                    {
                        "object": "block", "type": "heading_2",
                        "heading_2": {"rich_text": [{"text": {"content": "Root Cause"}}]},
                    },
                    {
                        "object": "block", "type": "paragraph",
                        "paragraph": {"rich_text": [{"text": {"content": payload.get("root_cause", "Under investigation")}}]},
                    },
                    {
                        "object": "block", "type": "heading_2",
                        "heading_2": {"rich_text": [{"text": {"content": "Immediate Actions"}}]},
                    },
                    {
                        "object": "block", "type": "paragraph",
                        "paragraph": {"rich_text": [{"text": {"content": actions_md or "No actions recorded"}}]},
                    },
                ],
            )

            result = {"status": "created", "page_id": page["id"], "url": page.get("url", "")}
            logger.info("notion_tool.created", page_id=page["id"])
            return result

        except Exception as e:
            logger.error("notion_tool.failed", error=str(e))
            raise
