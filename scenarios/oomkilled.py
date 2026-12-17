"""
OOMKilled Incident Scenario.

Timeline:
  T+0s    Memory usage begins climbing toward limit
  T+30s   Memory at 85% — WARNING logged
  T+50s   Memory at 95% — GC pressure increasing
  T+65s   OOM killer invoked — container terminated
  T+70s   Kubernetes Event: OOMKilling emitted
  T+75s   Prometheus alert: KubeContainerOOMKilled

Root Cause: Memory leak, insufficient resource limits, large dataset load.
Affected Services: etl-worker (analytics-prod), payment-service (payment-prod).
Expected Severity: SEV-2 (SEV-1 for payment-prod).
Expected Remediation: Increase memory limits, investigate heap dump, enable VPA.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone, timedelta


class OOMKilledScenario:
    INCIDENT_TYPE = "OOMKilled"
    BASE_SEVERITY = "SEV-2"

    WORKLOAD_MAP = {
        "payment-prod": ("payment-service", "payments"),
        "customer-api-prod": ("customer-api", "customer-api"),
        "analytics-prod": ("etl-worker", "etl"),
        "monitoring-cluster": ("prometheus", "monitoring"),
        "ml-serving-prod": ("triton-inference", "inference"),
    }

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.workload, self.namespace = self.WORKLOAD_MAP.get(
            cluster, ("unknown-service", "default")
        )
        self.pod_name = f"{self.workload}-{uuid.uuid4().hex[:10]}"
        self.memory_limit_mib = 512
        self.severity = "SEV-1" if cluster == "payment-prod" else self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        # Gradual memory ramp — realistic growth pattern
        memory_progression = [
            (0,  200, "INFO",  "Heap memory usage: 200MiB / 512MiB (39%)"),
            (10, 310, "INFO",  "Heap memory usage: 310MiB / 512MiB (61%)"),
            (20, 420, "WARN",  "Heap memory usage: 420MiB / 512MiB (82%) — GC pressure increasing"),
            (30, 470, "WARN",  "Heap memory usage: 470MiB / 512MiB (92%) — approaching limit"),
            (40, 500, "ERROR", "Heap memory usage: 500MiB / 512MiB (98%) — OOM risk CRITICAL"),
            (50, 512, "ERROR", "Memory limit exhausted — 512MiB / 512MiB (100%)"),
        ]

        for offset, mem, level, msg in memory_progression:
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
                "message": msg,
                "labels": {"app": self.workload, "env": "production"},
                "metrics": {
                    "memory_mib": mem,
                    "memory_limit_mib": self.memory_limit_mib,
                    "memory_percent": round(mem / self.memory_limit_mib * 100, 1),
                    "gc_pause_ms": max(0, (mem - 300) * 0.5),
                    "live_objects": mem * 1000,
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        # OOM kill event
        logs.append({
            "log_id": str(uuid.uuid4()),
            "timestamp": (base_time + timedelta(seconds=65)).isoformat(),
            "log_type": "kubernetes_event",
            "cluster": self.cluster,
            "namespace": self.namespace,
            "event": {
                "kind": "Event",
                "involvedObject": {"kind": "Pod", "name": self.pod_name,
                                   "namespace": self.namespace},
                "reason": "OOMKilling",
                "message": (f"Memory limit reached on node node-{self.cluster[:8]}-01. "
                            f"Killing container {self.workload} with args "
                            f"[server --port 8080]. Memory limit: {self.memory_limit_mib}Mi, "
                            "request: 256Mi"),
                "type": "Warning",
                "count": 1,
                "source": {"component": "kubelet"},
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
            "alert_name": "KubeContainerOOMKilled",
            "alert_severity": "critical",
            "state": "firing",
            "labels": {"pod": self.pod_name, "namespace": self.namespace,
                       "container": self.workload, "cluster": self.cluster},
            "annotations": {
                "summary": f"Container OOMKilled: {self.workload} in {self.namespace}",
                "description": ("Container was OOM killed. "
                                "Memory limit may be too low or application has a memory leak. "
                                "Consider increasing limits or enabling VPA."),
                "runbook_url": "https://runbooks.aegis.internal/oomkilled",
            },
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        })

        return logs
