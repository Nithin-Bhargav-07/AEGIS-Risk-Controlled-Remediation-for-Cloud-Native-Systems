"""
Incident Summary Agent.

Generates a professional, concise post-mortem summary of the incident response.
Produces structured Markdown output suitable for runbooks, incident tickets, and post-mortems.

Inputs:  Full IncidentState
Outputs: IncidentState.incident_summary (Markdown string)
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings

logger = structlog.get_logger(__name__)

SUMMARY_PROMPT = """You are a senior SRE writing a concise, professional incident post-mortem.

Write a Markdown incident summary with these sections:
## Executive Summary
(2 sentences — what happened and outcome)

## Timeline
(bullet points with T+Xs format)

## Root Cause
(technical 2-3 sentences)

## Impact Assessment
(services affected, user impact estimate, duration)

## Remediation Actions Taken
(numbered list of actions actually executed)

## Lessons Learned
(2-3 actionable insights)

## Follow-up Items
(numbered list with owners as [team-name])

Be precise and technical. Avoid corporate fluff. Use markdown formatting.
"""


class IncidentSummaryAgent:
    """Generates professional incident post-mortem summaries in Markdown."""

    def __init__(self):
        self.llm = build_chat_model(temperature=0.2)

    async def run(self, state: dict) -> dict:
        incident_id = state.get("incident_id", "unknown")
        cluster = state.get("cluster", "unknown")
        severity = state.get("severity", "SEV-3")
        anomalies = state.get("anomalies", [])
        decision = state.get("decision", {})
        tools_executed = state.get("tools_executed", [])
        # The post-mortem reports what was diagnosed, not the ground-truth label.
        diagnosed_fault = decision.get("root_cause", "Under investigation")

        ctx = {
            "incident_id": incident_id,
            "cluster": cluster,
            "severity": severity,
            "diagnosed_fault": diagnosed_fault,
            "anomalies": [a.get("description") for a in anomalies[:5]],
            "root_cause": decision.get("root_cause", "Under investigation"),
            "immediate_actions": [
                {
                    "action": a.get("action"),
                    "priority": a.get("priority"),
                    "risk_level": a.get("risk_level"),
                }
                for a in decision.get("immediate_actions", [])[:5]
            ],
            "tools_executed": [{"tool": t.get("tool"), "status": t.get("status")} for t in tools_executed],
            "escalation_required": decision.get("escalation_required", False),
            "agent_confidence": decision.get("confidence", 0),
        }

        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=SUMMARY_PROMPT),
                HumanMessage(content=f"Generate post-mortem:\n{json.dumps(ctx, indent=2)}"),
            ])
            summary = response.content
        except Exception as e:
            logger.error("summary_agent.failed", error=str(e))
            summary = (
                f"# Incident Summary: {incident_id}\n\n"
                f"**Severity**: {severity}  |  **Cluster**: {cluster}  |  **Fault**: {diagnosed_fault}\n\n"
                f"**Root Cause**: {decision.get('root_cause', 'Under investigation')}\n\n"
                f"*Summary generation failed: {e}*"
            )

        logger.info("summary_agent.done", incident_id=incident_id)
        return {**state, "incident_summary": summary}
