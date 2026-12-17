"""
Severity Classification Agent.

Implements hybrid rule-based scoring + LLM refinement with confidence scoring.

Severity Rubric:
  SEV-0: Complete outage, payment disruption, data loss risk, API server down
  SEV-1: Major degradation, >10% users impacted, SLA breach imminent
  SEV-2: Partial degradation, <10% users impacted, service operational
  SEV-3: Single component failure, no user impact, scheduled remediation
  SEV-4: Advisory, proactive maintenance, no action required

Inputs:  IncidentState.anomalies, parsed_events, cluster
Outputs: IncidentState.severity, severity_score, confidence

The classifier is deliberately label-free: it never reads ``incident_type`` from
the raw logs. Severity is derived from the anomalies that were actually detected
(their contribution, breadth, and type) plus the cluster's business criticality.
Using the ground-truth scenario label here would make severity "prediction"
trivial and inflate every downstream metric.
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings

logger = structlog.get_logger(__name__)

SEVERITY_PROMPT = """You are a Kubernetes SRE severity classification expert.

Classify incident severity using this rubric:

SEV-0 (P0-CRITICAL): Complete payment/auth/core outage. Data loss risk. Immediate all-hands.
  Examples: API server down, payment cluster outage, cascading failure affecting >50% requests
SEV-1 (P1-HIGH): Major degradation. >10% users impacted. SLA breach within 1 hour.
  Examples: CrashLoopBackOff on critical service, OOMKilled payments, API latency >1s
SEV-2 (P2-MEDIUM): Partial degradation. <10% users impacted. Service degraded but running.
  Examples: Single pod OOMKill, disk pressure, Helm rollback failure, service mesh issue
SEV-3 (P3-LOW): Single pod/component failure. No user impact. Scheduled remediation OK.
  Examples: CPU throttling, single pod eviction, non-critical CrashLoop
SEV-4 (P4-INFO): Advisory. Proactive maintenance. No urgency.
  Examples: Certificate expiring in 30d, HPA scaling event, routine restart

Business criticality boosts:
  payment-prod: all severities bump up by 1 (SEV-2 → SEV-1, SEV-1 → SEV-0)
  customer-api-prod, monitoring-cluster, ml-serving-prod: SEV-3+ may bump to SEV-2
  analytics-prod: no boost

Return JSON only:
{
  "severity": "SEV-0|SEV-1|SEV-2|SEV-3|SEV-4",
  "severity_score": 0.0-1.0,
  "confidence": 0.0-1.0,
  "reasoning": "concise 2-sentence explanation",
  "escalation_required": true/false,
  "escalation_target": "team or null",
  "tool_routing": ["email","notion","slack","incident_ticket"],
  "retrieval_priority": "HIGH|MEDIUM|LOW"
}
"""

CRITICALITY_MULTIPLIERS: dict[str, float] = {
    "payment-prod": 1.5,
    "customer-api-prod": 1.2,
    "monitoring-cluster": 1.15,
    "ml-serving-prod": 1.1,
    "analytics-prod": 1.0,
}

SEVERITY_ORDER = ["SEV-0", "SEV-1", "SEV-2", "SEV-3", "SEV-4"]

CONTRIBUTION_WEIGHTS = {"HIGH": 0.30, "MEDIUM": 0.12, "LOW": 0.03}


class SeverityClassifierAgent:
    """Hybrid rule-based + LLM severity classifier with business criticality weighting."""

    def __init__(self):
        self.llm = build_chat_model(temperature=0)

    async def run(self, state: dict) -> dict:
        anomalies = state.get("anomalies", [])
        cluster = state.get("cluster", "unknown")

        rule_sev, rule_score = self._rule_classify(anomalies, cluster)
        llm_result = await self._llm_classify(anomalies, cluster, rule_sev)

        # LLM result takes precedence; rule provides floor
        final_sev = llm_result.get("severity", rule_sev)
        final_score = max(rule_score, llm_result.get("severity_score", 0.0))
        confidence = llm_result.get("confidence", 0.75)

        logger.info("severity_classifier.done",
                    incident_id=state.get("incident_id"),
                    severity=final_sev, score=final_score, confidence=confidence)

        return {
            **state,
            "severity": final_sev,
            "severity_score": final_score,
            "confidence": confidence,
            "agent_reasoning": (
                state.get("agent_reasoning", "") +
                f"\n[SeverityClassifier] {final_sev} (confidence={confidence:.2f}): "
                f"{llm_result.get('reasoning', rule_sev)}"
            ),
        }

    def _rule_classify(self, anomalies: list[dict], cluster: str) -> tuple[str, float]:
        """Score severity from anomaly evidence, not from the incident label."""
        multiplier = CRITICALITY_MULTIPLIERS.get(cluster, 1.0)

        contribution = 0.0
        components: set[str] = set()
        cascading = False
        for anomaly in anomalies:
            contribution += CONTRIBUTION_WEIGHTS.get(
                str(anomaly.get("severity_contribution", "")).upper(), 0.0
            )
            components.update(anomaly.get("affected_components") or [])
            if anomaly.get("anomaly_type") == "cascading_failure":
                cascading = True

        # Breadth: an incident touching many components is worse than the same
        # anomaly count concentrated on one pod.
        breadth = min(0.20, 0.05 * max(0, len(components) - 1))
        score = min(1.0, (contribution + breadth + (0.15 if cascading else 0.0)) * multiplier)
        if not anomalies:
            return "SEV-4", 0.0

        index = 4
        if score >= 0.90 or (cascading and score >= 0.60):
            index = 0
        elif score >= 0.65:
            index = 1
        elif score >= 0.35:
            index = 2
        elif score >= 0.10:
            index = 3

        # Business criticality bumps payment-prod up one level.
        if cluster == "payment-prod" and index > 0:
            index -= 1

        return SEVERITY_ORDER[index], score

    async def _llm_classify(self, anomalies: list[dict], cluster: str,
                             rule_sev: str) -> dict:
        ctx = {
            "cluster": cluster,
            "rule_based_suggestion": rule_sev,
            "high_severity_anomaly_count": sum(
                1 for a in anomalies if a.get("severity_contribution") == "HIGH"
            ),
            "anomaly_types": sorted({
                str(a.get("anomaly_type")) for a in anomalies if a.get("anomaly_type")
            }),
            "affected_components": sorted({
                component
                for a in anomalies
                for component in (a.get("affected_components") or [])
            })[:10],
            "anomaly_descriptions": [a.get("description") for a in anomalies[:5]],
            "anomaly_count": len(anomalies),
        }
        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=SEVERITY_PROMPT),
                HumanMessage(content=f"Classify:\n{json.dumps(ctx, indent=2)}"),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            return json.loads(content)
        except Exception as e:
            logger.error("severity_classifier.llm_failed", error=str(e))
            return {
                "severity": rule_sev, "severity_score": 0.5, "confidence": 0.6,
                "reasoning": f"LLM unavailable — using rule-based: {rule_sev}",
                "escalation_required": rule_sev in ("SEV-0", "SEV-1"),
                "tool_routing": ["email", "incident_ticket"] if rule_sev in ("SEV-0", "SEV-1") else ["incident_ticket"],
                "retrieval_priority": "HIGH" if rule_sev in ("SEV-0", "SEV-1") else "MEDIUM",
            }
