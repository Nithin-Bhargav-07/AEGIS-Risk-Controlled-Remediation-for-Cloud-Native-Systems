"""
Node Disk Pressure Scenario.

Timeline:
  T+0m    Disk usage at 72% — healthy
  T+10m   Disk usage at 82% — elevated (log rotation lag)
  T+20m   Disk usage at 89% — WARNING threshold approaching
  T+30m   Disk usage at 94% — eviction threshold met
  T+40m   Disk usage at 97% — pods begin eviction
  T+50m   Disk usage at 99% — node tainted with disk-pressure

Root Cause: Unbounded container logs, core dumps, ephemeral storage overuse.
Expected Severity: SEV-2.
Expected Remediation: Log rotation, delete core dumps, expand PVC, evict pods, drain node.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class DiskPressureScenario:
    INCIDENT_TYPE = "DiskPressure"
    BASE_SEVERITY = "SEV-2"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.node = f"node-{cluster[:8]}-02"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,  72, 360, "INFO",     "Disk usage nominal — 360GiB/500GiB"),
            (10, 82, 410, "WARN",     "Disk usage elevated — 410GiB/500GiB (82%)"),
            (20, 89, 445, "WARN",     "Disk usage critical threshold approaching — 445GiB/500GiB (89%)"),
            (30, 94, 470, "ERROR",    "Disk eviction soft threshold reached — 470GiB/500GiB (94%)"),
            (40, 97, 485, "CRITICAL", "Disk eviction hard threshold reached — 485GiB/500GiB (97%)"),
            (50, 99, 495, "CRITICAL", "Node disk pressure CRITICAL — eviction in progress"),
        ]

        for mins, pct, gib_used, level, message in steps:
            ts = base_time + timedelta(minutes=mins)
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": ts.isoformat(),
                "log_type": "node_metric",
                "cluster": self.cluster,
                "namespace": "kube-system",
                "node": self.node,
                "level": level,
                "message": message,
                "metrics": {
                    "disk_percent": pct,
                    "disk_gib_used": gib_used,
                    "disk_gib_total": 500,
                    "disk_gib_free": 500 - gib_used,
                    "inode_percent": round(pct * 0.6, 1),
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        # Eviction warning event
        logs.append({
            "log_id": str(uuid.uuid4()),
            "timestamp": (base_time + timedelta(minutes=45)).isoformat(),
            "log_type": "kubernetes_event",
            "cluster": self.cluster,
            "namespace": "default",
            "event": {
                "kind": "Event",
                "involvedObject": {"kind": "Node", "name": self.node},
                "reason": "EvictionThresholdMet",
                "message": (f"Evicting pod due to node disk pressure on {self.node}. "
                            "ephemeral-storage usage exceeds eviction hard threshold."),
                "type": "Warning",
                "count": 3,
                "source": {"component": "kubelet"},
            },
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        })

        # Node condition taint
        logs.append({
            "log_id": str(uuid.uuid4()),
            "timestamp": (base_time + timedelta(minutes=55)).isoformat(),
            "log_type": "kubernetes_event",
            "cluster": self.cluster,
            "namespace": "kube-system",
            "event": {
                "kind": "Event",
                "involvedObject": {"kind": "Node", "name": self.node},
                "reason": "NodeHasDiskPressure",
                "message": f"Node {self.node} has disk pressure condition — "
                           "taint node.kubernetes.io/disk-pressure applied",
                "type": "Warning",
                "count": 1,
                "source": {"component": "node-lifecycle-controller"},
            },
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        })

        return logs
