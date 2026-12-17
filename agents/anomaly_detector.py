"""
Anomaly Detection Agent.

Responsibilities:
  - Identifies statistical and pattern-based anomalies in parsed events
  - Hybrid approach: rule-based thresholds + LLM pattern reasoning
  - Detects: metric spikes, cascading patterns, threshold breaches, temporal anomalies
  - Scores anomalies with confidence levels

Inputs:  IncidentState.parsed_events
Outputs: IncidentState.anomalies
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings

logger = structlog.get_logger(__name__)

ANOMALY_PROMPT = """You are a Kubernetes SRE anomaly detection expert.

Analyze these parsed Kubernetes events and identify operationally significant anomalies.

For each anomaly detected, return:
{
  "anomaly_id": "unique-id",
  "anomaly_type": "metric_spike|pattern_anomaly|cascading_failure|threshold_breach|temporal_anomaly",
  "description": "Clear technical description",
  "affected_components": ["pod/service/node names"],
  "metrics_evidence": {"key": value},
  "confidence": 0.0-1.0,
  "severity_contribution": "HIGH|MEDIUM|LOW",
  "correlated_signals": ["related log_ids or signal names"]
}

Return a JSON array. If no significant anomalies, return [].
Focus only on operationally significant issues — ignore routine events.
"""


class AnomalyDetectorAgent:
    """Detects anomalies using rule-based thresholds + LLM pattern analysis."""

    THRESHOLDS = {
        "restart_count_critical": 5,
        "restart_count_warning": 3,
        "memory_critical_pct": 0.95,
        "memory_warning_pct": 0.85,
        "latency_critical_ms": 1000,
        "latency_warning_ms": 500,
        "disk_critical_pct": 95,
        "disk_warning_pct": 85,
        "error_rate_critical": 0.10,
        "error_rate_warning": 0.05,
        "cpu_throttle_critical_pct": 80,
    }

    def __init__(self):
        self.llm = build_chat_model(temperature=0)

    async def run(self, state: dict) -> dict:
        parsed_events = state.get("parsed_events", [])
        if not parsed_events:
            return {**state, "anomalies": []}

        rule_anomalies = self._rule_detect(parsed_events)
        llm_anomalies = await self._llm_detect(parsed_events)
        all_anomalies = self._merge(rule_anomalies, llm_anomalies)

        logger.info("anomaly_detector.complete",
                    incident_id=state.get("incident_id"),
                    anomalies=len(all_anomalies),
                    rule_count=len(rule_anomalies),
                    llm_count=len(llm_anomalies))

        return {**state, "anomalies": all_anomalies}

    def _rule_detect(self, events: list[dict]) -> list[dict]:
        anomalies = []
        for event in events:
            metrics = event.get("metrics", {})
            signals = event.get("severity_signals", [])
            log_id = event.get("log_id", "unknown")

            rc = metrics.get("restart_count", 0)
            if rc >= self.THRESHOLDS["restart_count_critical"]:
                anomalies.append({
                    "anomaly_id": f"rule-restart-{log_id[:8]}",
                    "anomaly_type": "threshold_breach",
                    "description": f"Pod restart count {rc} exceeds critical threshold",
                    "affected_components": [event.get("pod", "unknown")],
                    "metrics_evidence": {"restart_count": rc},
                    "confidence": 0.97,
                    "severity_contribution": "HIGH",
                    "correlated_signals": signals,
                })

            mem = metrics.get("memory_mib", 0)
            mem_limit = metrics.get("memory_limit_mib", 0)
            if mem_limit and (mem / mem_limit) >= self.THRESHOLDS["memory_critical_pct"]:
                anomalies.append({
                    "anomaly_id": f"rule-mem-{log_id[:8]}",
                    "anomaly_type": "threshold_breach",
                    "description": f"Memory {mem}/{mem_limit}MiB ({100*mem/mem_limit:.0f}%) — critical",
                    "affected_components": [event.get("pod", "unknown")],
                    "metrics_evidence": {"memory_mib": mem, "memory_limit_mib": mem_limit},
                    "confidence": 0.98,
                    "severity_contribution": "HIGH",
                    "correlated_signals": [],
                })

            latency = metrics.get("p99_latency_ms", 0)
            if latency >= self.THRESHOLDS["latency_critical_ms"]:
                anomalies.append({
                    "anomaly_id": f"rule-latency-{log_id[:8]}",
                    "anomaly_type": "metric_spike",
                    "description": f"p99 latency {latency}ms — critical threshold exceeded",
                    "affected_components": [event.get("workload", "unknown")],
                    "metrics_evidence": {"p99_latency_ms": latency},
                    "confidence": 0.95,
                    "severity_contribution": "HIGH",
                    "correlated_signals": [],
                })

            disk_pct = metrics.get("disk_percent", 0)
            if disk_pct >= self.THRESHOLDS["disk_critical_pct"]:
                anomalies.append({
                    "anomaly_id": f"rule-disk-{log_id[:8]}",
                    "anomaly_type": "threshold_breach",
                    "description": f"Node disk usage {disk_pct}% — eviction imminent",
                    "affected_components": [event.get("node", "unknown")],
                    "metrics_evidence": {"disk_percent": disk_pct},
                    "confidence": 0.99,
                    "severity_contribution": "HIGH",
                    "correlated_signals": [],
                })

            for signal in signals:
                if "k8s_event:BackOff" in signal:
                    anomalies.append({
                        "anomaly_id": f"rule-backoff-{log_id[:8]}",
                        "anomaly_type": "pattern_anomaly",
                        "description": "Kubernetes CrashLoopBackOff detected via Event reason",
                        "affected_components": [event.get("pod", "unknown")],
                        "metrics_evidence": {},
                        "confidence": 0.99,
                        "severity_contribution": "HIGH",
                        "correlated_signals": signals,
                    })
                    break

        return anomalies

    async def _llm_detect(self, events: list[dict]) -> list[dict]:
        events_json = json.dumps(events[:12], indent=2, default=str)
        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=ANOMALY_PROMPT),
                HumanMessage(content=f"Detect anomalies:\n\n{events_json}"),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            result = json.loads(content)
            return result if isinstance(result, list) else []
        except Exception as e:
            logger.error("anomaly_detector.llm_failed", error=str(e))
            return []

    def _merge(self, rule: list[dict], llm: list[dict]) -> list[dict]:
        merged = {a["anomaly_id"]: a for a in rule}
        for item in llm:
            aid = item.get("anomaly_id", f"llm-{len(merged)}")
            item.setdefault("anomaly_id", aid)
            if aid not in merged:
                merged[aid] = item
        return list(merged.values())
