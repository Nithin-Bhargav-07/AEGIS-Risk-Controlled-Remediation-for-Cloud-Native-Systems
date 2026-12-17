"""
DNS Resolution Failure Scenario.

Root Cause: CoreDNS pod crash, ndots misconfiguration, network policy blocking DNS.
Expected Severity: SEV-2.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class DNSResolutionFailureScenario:
    INCIDENT_TYPE = "DNSResolutionFailure"
    BASE_SEVERITY = "SEV-2"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.namespace = "kube-system"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,  "coredns",        "WARN",  "DNS query timeout: customer-api.customer-api.svc.cluster.local — retrying"),
            (5,  "customer-api",   "ERROR", "DNS resolution failed: dial tcp: lookup customer-db: no such host"),
            (15, "auth-service",   "ERROR", "Service discovery failed: NXDOMAIN for auth-service.auth.svc.cluster.local"),
            (25, "coredns",        "ERROR", "CoreDNS: upstream nameserver 10.96.0.10 unreachable — SERVFAIL"),
            (40, "customer-api",   "ERROR", "All DNS lookups failing — service mesh communication broken"),
        ]

        for offset, workload, level, message in steps:
            ns = "kube-system" if workload == "coredns" else "customer-api"
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": ns,
                "pod": f"{workload}-{uuid.uuid4().hex[:8]}",
                "workload": workload,
                "container": workload,
                "level": level,
                "message": message,
                "labels": {"app": workload},
                "metrics": {"dns_errors": offset},
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
