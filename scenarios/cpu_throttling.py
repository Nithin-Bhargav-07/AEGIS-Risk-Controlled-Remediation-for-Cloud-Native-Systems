"""
CPU Throttling Scenario.

Root Cause: CPU limits set too low for workload spikes.
Expected Severity: SEV-3.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class CPUThrottlingScenario:
    INCIDENT_TYPE = "CPUThrottling"
    BASE_SEVERITY = "SEV-3"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.workload = "analytics-api" if cluster == "analytics-prod" else "customer-api"
        self.namespace = "analytics" if cluster == "analytics-prod" else "customer-api"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        throttle_steps = [
            (0,  20,  "INFO",  "CPU throttle rate: 20% — within normal range"),
            (10, 45,  "WARN",  "CPU throttle rate: 45% — request latency increasing"),
            (20, 68,  "WARN",  "CPU throttle rate: 68% — container CPU-limited"),
            (30, 82,  "ERROR", "CPU throttle rate: 82% — severe throttling affecting p99 latency"),
            (40, 91,  "ERROR", "CPU throttle rate: 91% — container at CPU limit ceiling"),
        ]

        for offset, throttle_pct, level, message in throttle_steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "pod": f"{self.workload}-{uuid.uuid4().hex[:8]}",
                "workload": self.workload,
                "container": self.workload,
                "level": level,
                "message": message,
                "labels": {"app": self.workload},
                "metrics": {
                    "cpu_throttle_pct": throttle_pct,
                    "cpu_millicores_requested": 1000,
                    "cpu_millicores_limit": 1000,
                    "cpu_throttle_periods": throttle_pct * 10,
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
