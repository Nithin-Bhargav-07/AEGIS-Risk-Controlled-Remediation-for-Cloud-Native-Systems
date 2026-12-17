"""
API Latency Spike Scenario.

Timeline:
  T+0s    Baseline p99: 45ms — healthy
  T+15s   p99: 120ms — slight degradation, traffic increase
  T+30s   p99: 350ms — timeout errors starting
  T+45s   p99: 800ms — upstream DB connection saturation
  T+60s   p99: 1500ms — circuit breaker opens
  T+75s   p99: 2100ms — SLA breach (200ms threshold)
  T+90s   p99: 3500ms — cascading upstream failures

Root Cause: Database connection pool exhaustion, slow query, upstream dependency.
Expected Severity: SEV-0 for payment-prod, SEV-1 otherwise.
Expected Remediation: Scale HPA, check DB pool, rollback recent deploy, circuit breaker.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone, timedelta


class APILatencySpikeScenario:
    INCIDENT_TYPE = "APILatencySpike"
    BASE_SEVERITY = "SEV-1"

    WORKLOAD_MAP = {
        "payment-prod": ("payment-gateway", "gateway"),
        "customer-api-prod": ("customer-api", "customer-api"),
        "analytics-prod": ("analytics-api", "analytics"),
        "monitoring-cluster": ("grafana", "monitoring"),
        "ml-serving-prod": ("inference-gateway", "inference"),
    }

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.workload, self.namespace = self.WORKLOAD_MAP.get(
            cluster, ("api-service", "default")
        )
        self.pod_name = f"{self.workload}-{uuid.uuid4().hex[:8]}"
        self.severity = "SEV-0" if cluster == "payment-prod" else self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,  45,   0,   "INFO",  "p99 latency: 45ms — nominal"),
            (15, 120,  5,   "INFO",  "p99 latency: 120ms — slight elevation, monitoring"),
            (30, 350,  25,  "WARN",  "p99 latency: 350ms — exceeds p95 baseline, investigating"),
            (45, 800,  180, "WARN",  "p99 latency: 800ms — upstream DB timeout errors increasing"),
            (60, 1500, 420, "ERROR", "p99 latency: 1500ms — SLA BREACH (threshold: 200ms) circuit breaker OPEN"),
            (75, 2100, 680, "ERROR", "p99 latency: 2100ms — critical degradation, error budget depleted"),
            (90, 3500, 950, "ERROR", "p99 latency: 3500ms — cascading upstream failures detected"),
        ]

        for offset, latency, timeout_count, level, message in steps:
            ts = base_time + timedelta(seconds=offset)
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": ts.isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "node": f"node-{self.cluster[:8]}-01",
                "pod": self.pod_name,
                "workload": self.workload,
                "container": self.workload,
                "level": level,
                "message": message,
                "labels": {"app": self.workload, "env": "production"},
                "metrics": {
                    "p99_latency_ms": latency,
                    "p95_latency_ms": int(latency * 0.7),
                    "p50_latency_ms": int(latency * 0.3),
                    "request_rate": random.randint(800, 2000),
                    "error_rate": round(timeout_count / max(1, random.randint(1000, 2000)), 4),
                    "upstream_timeout_count": timeout_count,
                    "db_pool_active": min(50, timeout_count // 5 + 10),
                    "db_pool_max": 50,
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        # Prometheus alert
        logs.append({
            "log_id": str(uuid.uuid4()),
            "timestamp": (base_time + timedelta(seconds=75)).isoformat(),
            "log_type": "prometheus_alert",
            "cluster": self.cluster,
            "alert_name": "HighAPILatency",
            "alert_severity": "critical",
            "state": "firing",
            "labels": {"service": self.workload, "namespace": self.namespace, "cluster": self.cluster},
            "annotations": {
                "summary": f"API latency SLA breach: {self.workload}",
                "description": f"p99 latency > 2000ms for 5 minutes. SLA threshold: 200ms.",
                "runbook_url": "https://runbooks.aegis.internal/api-latency",
            },
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        })

        return logs
