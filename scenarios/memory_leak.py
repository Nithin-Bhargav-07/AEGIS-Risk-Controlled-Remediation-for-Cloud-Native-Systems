"""
Memory Leak Scenario — slow, sustained heap growth leading to OOM.

Timeline:
  T+0m    Baseline memory: 200MiB, GC functioning normally
  T+5m    Memory: 245MiB — GC pressure beginning
  T+10m   Memory: 290MiB — live objects count elevated
  T+15m   Memory: 335MiB — GC pauses >100ms
  T+20m   Memory: 380MiB — WARNING emitted, alert pending
  T+25m   Memory: 425MiB — GC pauses >500ms
  T+30m   Memory: 470MiB — CRITICAL, OOM imminent

Root Cause: Unclosed file handles, growing in-memory cache, circular references.
Expected Severity: SEV-2.
Expected Remediation: Rolling restart, heap dump analysis, disable caching, fix code.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class MemoryLeakScenario:
    INCIDENT_TYPE = "MemoryLeak"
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
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,   200, 0,   "INFO",  "GC: heap_live=200MiB gc_pauses=2ms — normal"),
            (5,   245, 8,   "INFO",  "GC: heap_live=245MiB gc_pauses=8ms — slight pressure"),
            (10,  290, 35,  "WARN",  "GC: heap_live=290MiB gc_pauses=35ms — elevated"),
            (15,  335, 95,  "WARN",  "GC: heap_live=335MiB gc_pauses=95ms — live objects growing"),
            (20,  380, 210, "WARN",  "GC: heap_live=380MiB gc_pauses=210ms — WARN possible memory leak"),
            (25,  425, 520, "ERROR", "GC: heap_live=425MiB gc_pauses=520ms — memory leak suspected"),
            (30,  470, 950, "ERROR", "GC: heap_live=470MiB gc_pauses=950ms — OOM IMMINENT, initiating emergency GC"),
        ]

        for mins, mem_mib, gc_ms, level, message in steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(minutes=mins)).isoformat(),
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
                    "memory_mib": mem_mib,
                    "gc_pause_ms": gc_ms,
                    "live_objects_count": mem_mib * 1000,
                    "heap_allocated_objects": mem_mib * 800,
                    "goroutines": 150 + mins * 10,
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
