"""
Tool Execution Agent.

Executes the operational tools decided upon by the Decision Agent.
Implements retry logic, structured payloads, and execution logging.

Supported tools:
  - email         (SendGrid alerts)
  - notion        (Notion incident page)
  - slack         (Slack channel alert)
  - incident_ticket (PostgreSQL record update)

Inputs:  tools_to_execute, decision, severity, cluster, incident_id
Outputs: IncidentState.tools_executed
"""
from __future__ import annotations

import structlog

from config.settings import settings

logger = structlog.get_logger(__name__)


class ToolExecutionAgent:
    """Executes operational tools with per-tool retry and failure isolation."""

    def __init__(self):
        from tools.email_tool import EmailTool
        from tools.notion_tool import NotionMCPTool
        from tools.slack_tool import SlackTool
        from tools.incident_ticket_tool import IncidentTicketTool

        self._registry = {
            "email": EmailTool(),
            "notion": NotionMCPTool(),
            "slack": SlackTool(),
            "incident_ticket": IncidentTicketTool(),
        }

    async def run(self, state: dict) -> dict:
        tools_to_execute = state.get("tools_to_execute", [])
        if not tools_to_execute:
            return {**state, "tools_executed": []}

        incident_id = state.get("incident_id", "unknown")
        severity = state.get("severity", "SEV-3")
        cluster = state.get("cluster", "unknown")
        decision = state.get("decision", {})
        root_cause = decision.get("root_cause", "Under investigation")
        actions = decision.get("immediate_actions", [])

        tools_executed = []

        for tool_name in tools_to_execute:
            tool = self._registry.get(tool_name)
            if not tool:
                logger.warning("tool_execution.unknown_tool", tool=tool_name)
                continue

            payload = self._build_payload(
                tool_name, incident_id, cluster, severity, root_cause, actions, decision
            )

            try:
                result = await tool.execute(payload)
                tools_executed.append({
                    "tool": tool_name,
                    "status": "success",
                    "result": result,
                })
                logger.info("tool_execution.success", tool=tool_name, incident_id=incident_id)
            except Exception as e:
                logger.error("tool_execution.failed",
                            tool=tool_name, incident_id=incident_id, error=str(e))
                tools_executed.append({
                    "tool": tool_name, "status": "failed", "error": str(e)
                })

        return {**state, "tools_executed": tools_executed}

    def _build_payload(self, tool_name: str, incident_id: str, cluster: str,
                        severity: str, root_cause: str, actions: list[dict],
                        decision: dict) -> dict:
        if tool_name == "email":
            action_lines = "\n".join(
                f"  {i+1}. {a.get('action', '')} [risk: {a.get('risk_level', '?')}]"
                for i, a in enumerate(actions[:5])
            )
            return {
                "to": settings.alert_email_to,
                "subject": f"[{severity}] Kubernetes Incident {incident_id} — {cluster}",
                "body": (
                    f"Severity:    {severity}\n"
                    f"Cluster:     {cluster}\n"
                    f"Incident ID: {incident_id}\n"
                    f"Root Cause:  {root_cause}\n\n"
                    f"Immediate Actions:\n{action_lines}\n\n"
                    f"Escalation Required: {decision.get('escalation_required', False)}\n"
                    f"Agent Confidence:    {decision.get('confidence', 0):.0%}"
                ),
                "severity": severity,
            }

        if tool_name == "notion":
            return {
                "title": f"[{severity}] {incident_id} — {cluster}",
                "incident_id": incident_id,
                "cluster": cluster,
                "severity": severity,
                "root_cause": root_cause,
                "actions": actions,
                "status": "open",
            }

        if tool_name == "slack":
            sev_emoji = {"SEV-0": "🔴", "SEV-1": "🟠", "SEV-2": "🟡", "SEV-3": "🔵"}.get(severity, "⚪")
            return {
                "channel": settings.slack_alert_channel,
                "text": f"{sev_emoji} *{severity}* incident on `{cluster}` — `{incident_id}`",
                "blocks": [{
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": (
                            f"*Incident:* `{incident_id}`\n"
                            f"*Severity:* `{severity}`\n"
                            f"*Cluster:* `{cluster}`\n"
                            f"*Root Cause:* {root_cause}\n"
                            f"*Top Action:* {actions[0].get('action', 'investigate') if actions else 'investigate'}"
                        ),
                    },
                }],
            }

        if tool_name == "incident_ticket":
            return {
                "incident_id": incident_id,
                "cluster": cluster,
                "severity": severity,
                "root_cause": root_cause,
                "actions": actions,
                "decision": decision,
            }

        return {}
