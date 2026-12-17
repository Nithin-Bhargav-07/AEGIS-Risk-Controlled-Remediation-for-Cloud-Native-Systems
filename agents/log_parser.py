"""
Log Parser Agent.

Responsibilities:
  - Parses and normalizes raw structured JSON logs from all log types
  - Extracts structured incident signals using rule-based + LLM hybrid
  - Identifies key fields: pod, workload, namespace, exit codes, restart counts
  - Filters noise entries before downstream processing

Inputs:  IncidentState.raw_logs
Outputs: IncidentState.parsed_events
"""
from __future__ import annotations

import json
import re

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings

logger = structlog.get_logger(__name__)

SYSTEM_PROMPT = """You are a Kubernetes SRE log parsing specialist.

Analyze raw Kubernetes log entries and extract structured incident signals.

For each log entry return a JSON object with:
- severity_signals: list of strings indicating warning/error conditions found
- root_cause_hints: list of error messages or stack traces hinting at root cause
- key_fields: {event_reason, exit_code, restart_count, latency_ms, memory_pct}
- is_noise: true if this is a routine unrelated system event

Return a JSON array. One element per input log entry. Preserve order.
"""


class LogParserAgent:
    """Parses and normalizes raw Kubernetes log entries using rule-based + LLM approach."""

    def __init__(self):
        self.llm = build_chat_model(temperature=0)

    async def run(self, state: dict) -> dict:
        raw_logs = state.get("raw_logs", [])
        if not raw_logs:
            return {**state, "parsed_events": []}

        logger.info("log_parser.start", incident_id=state.get("incident_id"),
                    log_count=len(raw_logs))

        rule_parsed = [self._rule_parse(log) for log in raw_logs]

        # LLM enrichment only for logs flagged as requiring deeper analysis
        ambiguous_idxs = [i for i, p in enumerate(rule_parsed) if p.get("requires_llm")]
        if ambiguous_idxs:
            ambiguous_logs = [raw_logs[i] for i in ambiguous_idxs]
            llm_results = await self._llm_parse(ambiguous_logs)
            for idx, llm_result in zip(ambiguous_idxs, llm_results):
                if isinstance(llm_result, dict):
                    rule_parsed[idx]["root_cause_hints"].extend(
                        llm_result.get("root_cause_hints", [])
                    )
                    rule_parsed[idx]["severity_signals"].extend(
                        llm_result.get("severity_signals", [])
                    )

        parsed_events = [p for p in rule_parsed if not p.get("is_noise")]

        logger.info("log_parser.complete", incident_id=state.get("incident_id"),
                    parsed=len(parsed_events),
                    noise_filtered=len(raw_logs) - len(parsed_events))

        return {**state, "parsed_events": parsed_events}

    def _rule_parse(self, log: dict) -> dict:
        parsed = {
            "log_id": log.get("log_id"),
            "timestamp": log.get("timestamp"),
            "log_type": log.get("log_type", "application"),
            "cluster": log.get("cluster"),
            "namespace": log.get("namespace"),
            "pod": log.get("pod"),
            "workload": log.get("workload"),
            "node": log.get("node"),
            "level": log.get("level", "INFO"),
            "message": log.get("message", ""),
            "metrics": log.get("metrics", {}),
            "incident_id": log.get("incident_id"),
            "severity_signals": [],
            "root_cause_hints": [],
            "key_fields": {},
            "is_noise": log.get("log_type") == "noise",
            "requires_llm": False,
        }

        if parsed["is_noise"]:
            return parsed

        msg = log.get("message", "")
        metrics = log.get("metrics", {})

        if log.get("level") in ("ERROR", "CRITICAL", "FATAL"):
            parsed["severity_signals"].append(f"level:{log['level']}")

        if log.get("log_type") == "kubernetes_event":
            event = log.get("event", {})
            reason = event.get("reason", "")
            high_severity_reasons = {
                "BackOff", "OOMKilling", "Evicted", "FailedScheduling",
                "Unhealthy", "EvictionThresholdMet", "NodeHasDiskPressure",
                "NodeHasMemoryPressure",
            }
            if reason in high_severity_reasons:
                parsed["severity_signals"].append(f"k8s_event:{reason}")
                parsed["root_cause_hints"].append(event.get("message", ""))
                parsed["requires_llm"] = True
            parsed["key_fields"]["event_reason"] = reason

        if log.get("log_type") == "prometheus_alert":
            parsed["severity_signals"].append(f"prom_alert:{log.get('alert_name', '')}")
            parsed["key_fields"]["alert_name"] = log.get("alert_name")
            parsed["requires_llm"] = True

        if log.get("log_type") == "audit":
            audit = log.get("audit", {})
            code = audit.get("responseStatus", {}).get("code", 200)
            if code == 403:
                parsed["severity_signals"].append("rbac:forbidden")
                parsed["root_cause_hints"].append(
                    audit.get("responseStatus", {}).get("message", "")
                )

        rc = metrics.get("restart_count", 0)
        if rc >= 5:
            parsed["severity_signals"].append(f"restart_count_critical:{rc}")
        elif rc >= 3:
            parsed["severity_signals"].append(f"restart_count_warning:{rc}")

        mem = metrics.get("memory_mib", 0)
        mem_limit = metrics.get("memory_limit_mib", 0)
        if mem_limit and (mem / mem_limit) >= 0.95:
            parsed["severity_signals"].append("memory_near_limit_critical")
        elif mem_limit and (mem / mem_limit) >= 0.85:
            parsed["severity_signals"].append("memory_near_limit_warning")

        latency = metrics.get("p99_latency_ms", 0)
        if latency >= 1000:
            parsed["severity_signals"].append(f"high_latency_critical:{latency}ms")
            parsed["requires_llm"] = True
        elif latency >= 500:
            parsed["severity_signals"].append(f"high_latency_warning:{latency}ms")

        disk_pct = metrics.get("disk_percent", 0)
        if disk_pct >= 95:
            parsed["severity_signals"].append(f"disk_pressure_critical:{disk_pct}%")
        elif disk_pct >= 85:
            parsed["severity_signals"].append(f"disk_pressure_warning:{disk_pct}%")

        error_patterns = [
            r"panic:", r"SIGSEGV", r"fatal error", r"OOMKill",
            r"connection refused", r"dial timeout", r"RBAC.*forbidden",
            r"CrashLoopBackOff", r"evict", r"circuit breaker",
        ]
        for pattern in error_patterns:
            if re.search(pattern, msg, re.IGNORECASE):
                parsed["root_cause_hints"].append(msg[:300])
                parsed["requires_llm"] = True
                break

        return parsed

    async def _llm_parse(self, logs: list[dict]) -> list[dict]:
        logs_json = json.dumps(logs[:12], indent=2, default=str)
        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=SYSTEM_PROMPT),
                HumanMessage(content=f"Parse these log entries:\n\n{logs_json}"),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            result = json.loads(content)
            return result if isinstance(result, list) else []
        except Exception as e:
            logger.error("log_parser.llm_failed", error=str(e))
            return [{} for _ in logs]
