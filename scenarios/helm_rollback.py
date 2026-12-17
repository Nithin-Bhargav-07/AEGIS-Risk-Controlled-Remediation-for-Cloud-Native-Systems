"""
Helm Deployment Rollback Failure Scenario.

Timeline:
  T+0s    New Helm release deployed — v2.5.0 → v2.6.0
  T+30s   Deployment progressing — new pods starting
  T+60s   New pods failing health checks — readiness probes failing
  T+90s   Automated rollback triggered — helm rollback initiated
  T+120s  Rollback stuck — previous revision PVCs conflict
  T+150s  Manual intervention required — cluster state inconsistent

Root Cause: Breaking schema migration, incompatible config change, PVC binding conflict.
Expected Severity: SEV-2.
Expected Remediation: Manual Helm rollback, fix PVC conflicts, apply schema rollback.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class HelmRollbackFailureScenario:
    INCIDENT_TYPE = "HelmRollbackFailure"
    BASE_SEVERITY = "SEV-2"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.namespace = "payments" if cluster == "payment-prod" else "customer-api"
        self.release = "payment-service" if cluster == "payment-prod" else "customer-api"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,   "INFO",  f"helm upgrade {self.release} --version 2.6.0 — started"),
            (30,  "INFO",  f"Deployment progressing: 0/3 new pods ready"),
            (60,  "WARN",  f"Readiness probe failing for new pods — HTTP 503: database migration not complete"),
            (90,  "ERROR", f"Deployment rollout failed: deadline exceeded — initiating rollback"),
            (120, "ERROR", f"helm rollback {self.release} 4 — FAILED: PVC {self.release}-data-0 binding conflict"),
            (150, "ERROR", f"Rollback stuck — chart revision 4 and 5 both in FAILED state — manual intervention required"),
        ]

        for offset, level, message in steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "pod": f"helm-operator-{uuid.uuid4().hex[:8]}",
                "workload": "helm-operator",
                "container": "helm-operator",
                "level": level,
                "message": message,
                "labels": {"app": "helm-operator", "release": self.release},
                "metrics": {"helm_revision": 5, "helm_status": 0 if "FAILED" in message else 1},
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
