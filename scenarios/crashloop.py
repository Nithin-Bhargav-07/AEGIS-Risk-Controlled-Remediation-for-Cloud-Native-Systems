"""
CrashLoopBackOff Incident Scenario.

Timeline:
  T+0s    Pod starts, application crashes immediately (exit code 1)
  T+10s   Kubernetes restart #1 — BackOff starts
  T+30s   Pod crashes again — BackOff increases to 20s
  T+60s   Restart count reaches 5 — CrashLoopBackOff state
  T+120s  Prometheus alert fires: KubePodCrashLooping
  T+180s  On-call notified if severity >= SEV-1

Root Cause: Missing required env var, misconfigured liveness probe, or startup OOM.
Affected Services: Any stateless Deployment.
Expected Severity: SEV-2 (SEV-1 for payment-prod).
Expected Remediation: Inspect previous logs, check env vars, rollback or fix config, restart.
Expected Tools: email (SEV-1), notion, incident_ticket.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone, timedelta


class CrashLoopBackOffScenario:
    INCIDENT_TYPE = "CrashLoopBackOff"
    BASE_SEVERITY = "SEV-2"

    WORKLOAD_MAP = {
        "payment-prod": ("payment-service", "payments"),
        "customer-api-prod": ("customer-api", "customer-api"),
        "analytics-prod": ("analytics-api", "analytics"),
        "monitoring-cluster": ("alertmanager", "alerting"),
        "ml-serving-prod": ("inference-gateway", "inference"),
    }

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.workload, self.namespace = self.WORKLOAD_MAP.get(
            cluster, ("unknown-service", "default")
        )
        self.pod_name = f"{self.workload}-abc12-{uuid.uuid4().hex[:6]}"
        self.severity = "SEV-1" if cluster == "payment-prod" else self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        # T+0: Application crash on startup
        logs.append(self._app_log(base_time, "ERROR",
            "Application startup failed: missing required environment variable DATABASE_URL",
            restart_count=0, exit_code=1))

        # T+5: Initial BackOff
        logs.append(self._event_log(base_time + timedelta(seconds=5), "BackOff",
            f"Back-off restarting failed container {self.workload} in pod {self.pod_name}",
            "Warning", 1))

        # T+15: Second crash — stack trace
        logs.append(self._app_log(base_time + timedelta(seconds=15), "ERROR",
            "panic: runtime error: invalid memory address or nil pointer dereference\n"
            "\tgoroutine 1 [running]\n\tmain.main()\n\t/app/main.go:42 +0x1a2",
            restart_count=2, exit_code=1))

        # T+30: Liveness probe failure
        logs.append(self._app_log(base_time + timedelta(seconds=30), "WARN",
            "Liveness probe failed: HTTP probe failed with statuscode: 500 (expected 200)",
            restart_count=3, exit_code=None))

        # T+60: CrashLoopBackOff state entered
        logs.append(self._event_log(base_time + timedelta(seconds=60), "BackOff",
            f"Back-off 5m0s restarting failed container {self.workload} in pod {self.pod_name} "
            f"— CrashLoopBackOff state entered after {5} restarts",
            "Warning", 5))

        # T+90: Prometheus alert fires
        logs.append(self._prom_alert(base_time + timedelta(seconds=90)))

        return logs

    def _make_base(self, ts: datetime, log_type: str) -> dict:
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": ts.isoformat(),
            "log_type": log_type,
            "cluster": self.cluster,
            "namespace": self.namespace,
            "node": f"node-{self.cluster[:8]}-01",
            "workload": self.workload,
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        }

    def _app_log(self, ts: datetime, level: str, message: str,
                 restart_count: int, exit_code) -> dict:
        entry = self._make_base(ts, "application")
        entry.update({
            "pod": self.pod_name,
            "container": self.workload,
            "level": level,
            "message": message,
            "labels": {"app": self.workload, "env": "production"},
            "metrics": {
                "restart_count": restart_count,
                "exit_code": exit_code,
                "cpu_millicores": random.randint(10, 50),
                "memory_mib": random.randint(64, 256),
            },
        })
        return entry

    def _event_log(self, ts: datetime, reason: str, message: str,
                   event_type: str, count: int) -> dict:
        entry = self._make_base(ts, "kubernetes_event")
        entry.update({
            "event": {
                "kind": "Event",
                "involvedObject": {"kind": "Pod", "name": self.pod_name,
                                   "namespace": self.namespace},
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

    def _prom_alert(self, ts: datetime) -> dict:
        entry = self._make_base(ts, "prometheus_alert")
        entry.update({
            "alert_name": "KubePodCrashLooping",
            "alert_severity": "critical",
            "state": "firing",
            "labels": {
                "alertname": "KubePodCrashLooping",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "pod": self.pod_name,
                "severity": "critical",
            },
            "annotations": {
                "summary": f"Pod {self.pod_name} is crash looping",
                "description": (f"Pod {self.namespace}/{self.pod_name} has been restarting "
                                "for the last 15 minutes. Immediate investigation required."),
                "runbook_url": "https://runbooks.aegis.internal/crashloopbackoff",
            },
        })
        return entry
