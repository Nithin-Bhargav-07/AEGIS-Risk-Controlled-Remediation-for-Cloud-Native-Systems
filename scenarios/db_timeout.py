"""
Database Connection Timeout Scenario.

Timeline:
  T+0s    DB pool healthy: 8/50 connections
  T+10s   Slow query detected: 2.3s (threshold 500ms)
  T+20s   Pool filling: 30/50 connections — slow queries accumulating
  T+35s   Pool saturation: 48/50 — new requests timing out
  T+50s   Pool exhausted: 50/50 — connection refused errors
  T+65s   Application-level timeouts cascading — upstream services failing

Root Cause: Long-running query, missing index, connection leak, DB maintenance window.
Expected Severity: SEV-1 (SEV-0 for payment-prod).
Expected Remediation: Kill long queries, increase pool size, failover to read replica.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class DBTimeoutScenario:
    INCIDENT_TYPE = "DBTimeout"
    BASE_SEVERITY = "SEV-1"

    WORKLOAD_MAP = {
        "payment-prod": ("payment-service", "payments"),
        "customer-api-prod": ("customer-api", "customer-api"),
        "analytics-prod": ("etl-worker", "etl"),
        "monitoring-cluster": ("prometheus", "monitoring"),
        "ml-serving-prod": ("feature-server", "feature-store"),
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
            (0,  8,  50, 150,  "INFO",  "DB pool: 8/50 connections — query avg: 150ms"),
            (10, 15, 50, 2300, "WARN",  "Slow query detected: SELECT * FROM payments WHERE ... took 2300ms (threshold: 500ms)"),
            (20, 30, 50, 3800, "WARN",  "DB pool: 30/50 connections — slow query accumulation"),
            (35, 48, 50, 5200, "ERROR", "DB pool: 48/50 connections — new requests queuing"),
            (50, 50, 50, 8000, "ERROR", "DB pool EXHAUSTED: 50/50 — connection timeout after 8000ms"),
            (65, 50, 50, 30000,"ERROR", "DB connection refused — upstream services cascading failure"),
        ]

        for offset, pool_active, pool_max, query_ms, level, message in steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "pod": self.pod_name,
                "workload": self.workload,
                "container": self.workload,
                "level": level,
                "message": message,
                "labels": {"app": self.workload, "env": "production"},
                "metrics": {
                    "db_pool_active": pool_active,
                    "db_pool_max": pool_max,
                    "db_query_ms": query_ms,
                    "db_timeout_count": max(0, pool_active - 20),
                    "db_pool_utilization_pct": round(pool_active / pool_max * 100, 1),
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
