"""
Cascading Microservice Failure Scenario.

Timeline:
  T+0s    payment-db becomes slow — connection pool filling
  T+15s   payment-service timeouts → fraud-detector requests accumulating
  T+30s   fraud-detector pod backpressure → ledger-api requests failing
  T+45s   ledger-api pods crash — payment-gateway returning 503
  T+60s   Full payment cluster degraded — SEV-0 declared

Root Cause: Single slow downstream dependency cascading through the call chain.
Expected Severity: SEV-0.
Expected Remediation: Isolate failing service, enable circuit breakers, scale upstream services.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class CascadingFailureScenario:
    INCIDENT_TYPE = "CascadingFailure"
    BASE_SEVERITY = "SEV-0"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        cascade_steps = [
            (0,  "payments",        "payment-service",  "ERROR", "DB connection pool filling: 45/50 — slow queries detected"),
            (15, "fraud-detection", "fraud-detector",   "ERROR", "Upstream payment-service timeouts: 180/200 requests failing"),
            (30, "ledger",          "ledger-api",        "ERROR", "Backpressure from fraud-detector — request queue depth: 500"),
            (45, "ledger",          "ledger-api",        "ERROR", "Pod OOMKilled due to request queue overflow — restart #3"),
            (50, "gateway",         "payment-gateway",  "ERROR", "503 Service Unavailable — all upstream dependencies degraded"),
            (60, "payments",        "payment-service",  "ERROR", "FULL SERVICE OUTAGE — payment processing halted — SEV-0 declared"),
        ]

        for offset, namespace, workload, level, message in cascade_steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": namespace,
                "pod": f"{workload}-{uuid.uuid4().hex[:8]}",
                "workload": workload,
                "container": workload,
                "level": level,
                "message": message,
                "labels": {"app": workload, "env": "production"},
                "metrics": {"cascade_level": cascade_steps.index((offset, namespace, workload, level, message)) + 1},
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
