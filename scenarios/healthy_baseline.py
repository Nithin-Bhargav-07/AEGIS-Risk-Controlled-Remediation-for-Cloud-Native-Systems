"""
Healthy Baseline Scenario.

Generates nominal, healthy Kubernetes operational telemetry:
  - Normal HTTP 200 request processing
  - Successful liveness and readiness probe checks
  - Nominal CPU (<30%) and Memory (<45%) utilization
  - 0 restart count, 0 exit codes, 0 warning events, 0 alerts

Ground-truth: Healthy Baseline condition, SEV-4 (Normal), no remediation required.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone, timedelta


class HealthyBaselineScenario:
    INCIDENT_TYPE = "HealthyBaseline"
    BASE_SEVERITY = "SEV-4"

    WORKLOAD_MAP = {
        "payment-prod": ("payment-service", "payments"),
        "customer-api-prod": ("customer-api", "customer-api"),
        "analytics-prod": ("analytics-api", "analytics"),
        "monitoring-cluster": ("prometheus", "monitoring"),
        "ml-serving-prod": ("inference-gateway", "inference"),
    }

    def __init__(self, cluster: str, incident_id: str, seed: int | None = None):
        self.cluster = cluster
        self.incident_id = incident_id
        if seed is not None:
            random.seed(seed)
        self.workload, self.namespace = self.WORKLOAD_MAP.get(
            cluster, ("healthy-service", "default")
        )
        self.pod_name = f"{self.workload}-ok-{uuid.uuid4().hex[:6]}"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        nominal_events = [
            (0,  "INFO",  "Service initialized successfully on port 8080", 25, 120),
            (10, "INFO",  "HTTP GET /healthz 200 OK — probe latency 4ms", 28, 125),
            (20, "INFO",  "Processed 250 requests/sec — p99 latency 28ms", 32, 130),
            (30, "INFO",  "Database connection pool healthy: 12/100 active", 30, 132),
            (40, "INFO",  "HTTP GET /readyz 200 OK — service ready", 27, 135),
            (50, "INFO",  "Scheduled background worker sync completed successfully", 35, 138),
            (60, "INFO",  "Memory consumption nominal: 140MiB / 512MiB (27%)", 29, 140),
        ]

        for offset, level, msg, cpu, mem in nominal_events:
            ts = base_time + timedelta(seconds=offset)
            logs.append(self._app_log(ts, level, msg, cpu=cpu, mem=mem))

        # Add normal Kubernetes event
        logs.append(self._event_log(
            base_time + timedelta(seconds=15),
            "Started",
            f"Container {self.workload} in pod {self.pod_name} started successfully",
            "Normal",
            1
        ))

        return logs

    def _make_base(self, ts: datetime, log_type: str) -> dict:
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": ts.isoformat(),
            "log_type": log_type,
            "cluster": self.cluster,
            "namespace": self.namespace,
            "workload": self.workload,
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        }

    def _app_log(self, ts: datetime, level: str, message: str,
                 cpu: int = 30, mem: int = 128) -> dict:
        entry = self._make_base(ts, "application")
        entry.update({
            "pod": self.pod_name,
            "container": self.workload,
            "level": level,
            "message": message,
            "labels": {"app": self.workload, "env": "production"},
            "metrics": {
                "restart_count": 0,
                "exit_code": 0,
                "cpu_millicores": cpu,
                "memory_mib": mem,
                "p99_latency_ms": 25,
                "error_rate_pct": 0.0,
            },
        })
        return entry

    def _event_log(self, ts: datetime, reason: str, message: str,
                   event_type: str, count: int) -> dict:
        entry = self._make_base(ts, "kubernetes_event")
        entry.update({
            "event": {
                "kind": "Event",
                "involvedObject": {
                    "kind": "Pod",
                    "name": self.pod_name,
                    "namespace": self.namespace
                },
                "reason": reason,
                "message": message,
                "type": event_type,
                "count": count,
                "firstTimestamp": ts.isoformat(),
                "lastTimestamp": ts.isoformat(),
                "source": {"component": "kubelet"},
            }
        })
        return entry
