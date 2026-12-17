"""
Injects realistic noise into log streams to simulate production behavior.
Noise includes: verbose debug output, routine system events, unrelated workload logs.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone

NOISE_MESSAGES = [
    {"level": "DEBUG", "message": "gc(3) 14ms, heap_alloc=42mb freed=8mb"},
    {"level": "DEBUG", "message": "connection pool: 12/50 connections active, idle: 38"},
    {"level": "INFO",  "message": "metrics endpoint /metrics scraped successfully (200 OK)"},
    {"level": "INFO",  "message": "config watcher: no changes detected in last interval"},
    {"level": "DEBUG", "message": "span ended: trace_id=abc123 duration=3.2ms status=OK"},
    {"level": "INFO",  "message": "lease renewed by controller-manager — TTL: 15s"},
    {"level": "DEBUG", "message": "etcd compaction: rev=1234567 duration=120ms freed=45MB"},
    {"level": "INFO",  "message": "certificate rotation scheduled in 89 days"},
    {"level": "DEBUG", "message": "reflector resync triggered for v1/pods"},
    {"level": "INFO",  "message": "Node heartbeat received from node-01 — all conditions healthy"},
    {"level": "INFO",  "message": "Endpoints updated for service kube-dns — 3 addresses"},
    {"level": "DEBUG", "message": "Informer cache synced for Deployment"},
    {"level": "DEBUG", "message": "watch event received: MODIFIED v1/Pod kube-system/coredns"},
    {"level": "INFO",  "message": "Horizontal pod autoscaler: current replicas match desired"},
    {"level": "DEBUG", "message": "admission webhook response time: 2.1ms"},
]


class NoiseInjector:
    """
    Randomly injects noise log entries into batches to simulate production stream characteristics.
    Noise entries do NOT carry incident_id and are filtered out by the LogParserAgent.
    """

    def __init__(self, noise_ratio: float = 0.30):
        self.noise_ratio = noise_ratio

    def inject(self, logs: list[dict]) -> list[dict]:
        """Insert noise entries around each log entry based on noise_ratio probability."""
        result = []
        for log in logs:
            result.append(log)
            if random.random() < self.noise_ratio:
                result.append(self._make_noise_entry(log))
        # Shuffle to interleave noise realistically
        random.shuffle(result)
        return result

    def _make_noise_entry(self, base_log: dict) -> dict:
        noise = random.choice(NOISE_MESSAGES)
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "log_type": "noise",
            "cluster": base_log.get("cluster", "unknown"),
            "namespace": "kube-system",
            "node": base_log.get("node", "node-01"),
            "pod": f"kube-system-ctrl-{uuid.uuid4().hex[:8]}",
            "workload": "controller-manager",
            "container": "controller-manager",
            "level": noise["level"],
            "message": noise["message"],
            "labels": {"component": "kube-system", "tier": "control-plane"},
            "metrics": {},
            "incident_id": None,
            "incident_type": None,
            "severity": None,
        }
