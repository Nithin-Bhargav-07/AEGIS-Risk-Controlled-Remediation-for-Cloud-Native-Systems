"""
Kubernetes API Server Degradation Scenario.

Timeline:
  T+0s    API server response times climbing: 200ms → 800ms
  T+20s   etcd latency spiking — leader election slow
  T+35s   Controller manager unable to reconcile — watches timing out
  T+50s   Kubectl commands hanging — 504 Gateway Timeout
  T+65s   Node heartbeats failing — nodes reporting NotReady

Root Cause: etcd disk I/O saturation, network partition, control plane overload.
Expected Severity: SEV-0 (always, regardless of cluster).
Expected Remediation: etcd defragmentation, add control plane nodes, network investigation.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class APIServerDegradationScenario:
    INCIDENT_TYPE = "APIServerDegradation"
    BASE_SEVERITY = "SEV-0"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,  "kube-apiserver",      "kube-system", "WARN",  "API server p99 latency: 800ms — etcd read latency elevated"),
            (20, "etcd",                "kube-system", "ERROR", "etcd: slow fdatasync (2.1s > 1s threshold) — disk I/O bottleneck"),
            (35, "kube-controller",     "kube-system", "ERROR", "controller-manager: watch channel full — reconcile loop backlogged"),
            (50, "kube-apiserver",      "kube-system", "ERROR", "API server: 504 Gateway Timeout — etcd connection timeout after 10s"),
            (65, "node-lifecycle-ctrl", "kube-system", "ERROR", "Node heartbeat timeout: 3 nodes reporting NotReady — kubelet unreachable"),
        ]

        for offset, component, namespace, level, message in steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": namespace,
                "pod": f"{component}-{uuid.uuid4().hex[:8]}",
                "workload": component,
                "container": component,
                "level": level,
                "message": message,
                "labels": {"component": "control-plane", "tier": "control-plane"},
                "metrics": {
                    "apiserver_latency_ms": 200 + offset * 10,
                    "etcd_fsync_ms": max(0, offset * 30),
                    "not_ready_nodes": max(0, (offset - 50) // 15),
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
