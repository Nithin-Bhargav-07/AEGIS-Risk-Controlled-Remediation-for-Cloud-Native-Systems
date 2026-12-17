"""
Pod Eviction Scenario — node resource pressure triggers pod eviction.
Root Cause: Node memory/disk pressure, resource quota exceeded.
Expected Severity: SEV-3.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class PodEvictionScenario:
    INCIDENT_TYPE = "PodEviction"
    BASE_SEVERITY = "SEV-3"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.node = f"node-{cluster[:8]}-03"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        logs.append({
            "log_id": str(uuid.uuid4()),
            "timestamp": base_time.isoformat(),
            "log_type": "kubernetes_event",
            "cluster": self.cluster,
            "namespace": "default",
            "event": {
                "kind": "Event",
                "involvedObject": {"kind": "Node", "name": self.node},
                "reason": "NodeHasMemoryPressure",
                "message": f"Node {self.node} memory usage at 92% — eviction triggered",
                "type": "Warning",
                "count": 1,
                "source": {"component": "kubelet"},
            },
            "level": "WARN",
            "message": f"Node {self.node} entering memory pressure condition",
            "metrics": {"memory_pressure": True, "memory_percent": 92},
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        })

        # Pod eviction events
        for i, pod_suffix in enumerate(["abc12", "def34", "ghi56"]):
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=10 + i * 5)).isoformat(),
                "log_type": "kubernetes_event",
                "cluster": self.cluster,
                "namespace": "analytics" if self.cluster == "analytics-prod" else "customer-api",
                "event": {
                    "kind": "Event",
                    "involvedObject": {"kind": "Pod", "name": f"etl-worker-{pod_suffix}"},
                    "reason": "Evicted",
                    "message": f"The node had condition: [MemoryPressure]. Threshold quantity: 100Mi, available: 80Mi.",
                    "type": "Warning",
                    "count": 1,
                    "source": {"component": "kubelet"},
                },
                "level": "WARN",
                "message": f"Pod etl-worker-{pod_suffix} evicted due to node memory pressure",
                "metrics": {"evicted_pods": i + 1},
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs


# Patch the cluster reference
PodEvictionScenario.__init__.__globals__  # noqa: prevent linter warning
