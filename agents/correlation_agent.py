"""
Correlation Agent.

Responsibilities:
  - Queries long-term memory for semantically similar historical incidents
  - Identifies recurring failure patterns and recurrence rates
  - Provides prior remediation effectiveness context
  - Detects cross-cluster propagation risk

Inputs:  IncidentState.anomalies, parsed_events, severity, cluster
Outputs: IncidentState.correlated_incidents

The memory query is built from observed anomalies, not the ground-truth label.
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings
from memory.long_term import LongTermMemory

logger = structlog.get_logger(__name__)

CORRELATION_PROMPT = """You are a Kubernetes SRE correlation specialist.

Given a current incident and similar historical incidents from long-term memory,
identify patterns, recurrence, and what worked before.

Return JSON:
{
  "pattern_matches": [
    {"incident_id": "str", "similarity_score": 0.0-1.0, "pattern": "description"}
  ],
  "recurrence_count": int,
  "prior_fix_effectiveness": "HIGH|MEDIUM|LOW|UNKNOWN",
  "cross_cluster_risk": true/false,
  "recommended_context": "1-sentence summary for decision agent"
}
"""


class CorrelationAgent:
    """Correlates current incident with historical operational data."""

    def __init__(self):
        self.llm = build_chat_model(temperature=0)
        self.long_term = LongTermMemory()

    async def run(self, state: dict) -> dict:
        cluster = state.get("cluster", "unknown")
        anomalies = state.get("anomalies", [])
        fault_description = self._fault_description(anomalies, state.get("parsed_events", []))

        historical = await self.long_term.search_similar_incidents(
            cluster=cluster, fault_description=fault_description, limit=8
        )

        if not historical:
            return {**state, "correlated_incidents": []}

        ctx = {
            "current": {"cluster": cluster, "observed_fault": fault_description,
                        "anomaly_count": len(anomalies)},
            "historical": historical[:5],
        }

        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=CORRELATION_PROMPT),
                HumanMessage(content=json.dumps(ctx, indent=2, default=str)),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            result = json.loads(content)
        except Exception as e:
            logger.error("correlation_agent.failed", error=str(e))
            result = {
                "pattern_matches": [],
                "recurrence_count": len(historical),
                "prior_fix_effectiveness": "UNKNOWN",
                "cross_cluster_risk": False,
                "recommended_context": "Correlation unavailable",
            }

        logger.info("correlation_agent.done",
                    incident_id=state.get("incident_id"),
                    matches=len(result.get("pattern_matches", [])))

        return {**state, "correlated_incidents": result.get("pattern_matches", [])}

    @staticmethod
    def _fault_description(anomalies: list[dict], parsed_events: list[dict]) -> str:
        parts = [
            str(a.get("description")).strip()
            for a in anomalies[:4]
            if a.get("description")
        ]
        if not parts:
            parts = [
                str(e.get("event_type")).strip()
                for e in parsed_events[:4]
                if e.get("event_type")
            ]
        return "; ".join(dict.fromkeys(parts)) or "unclassified workload degradation"
