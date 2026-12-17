"""
Service Mesh Networking Issue Scenario (Istio/Linkerd).

Timeline:
  T+0s    Sidecar proxy restart — temporary connection disruption
  T+15s   mTLS handshake failures between services
  T+30s   Circuit breaker opens — 50% requests failing
  T+45s   Envoy proxy 503 upstream connect errors
  T+60s   Traffic routing broken — VirtualService misconfiguration detected

Root Cause: Envoy sidecar version mismatch, expired mTLS cert, misconfigured VirtualService.
Expected Severity: SEV-2.
Expected Remediation: Restart sidecar proxies, rotate mTLS certs, fix VirtualService config.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class ServiceMeshScenario:
    INCIDENT_TYPE = "ServiceMeshNetworkIssue"
    BASE_SEVERITY = "SEV-2"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.namespace = "payments" if cluster == "payment-prod" else "customer-api"
        self.severity = self.BASE_SEVERITY

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        steps = [
            (0,  "WARN",  "Envoy sidecar proxy restarting — connection pool reset"),
            (15, "ERROR", "mTLS handshake failed: certificate verify failed (UNABLE_TO_GET_ISSUER_CERT)"),
            (30, "ERROR", "Circuit breaker OPEN: 50% of requests to payment-service.payments.svc failing"),
            (45, "ERROR", "Envoy upstream_cx_connect_fail: 503 upstream connect error after 5 attempts"),
            (60, "ERROR", "VirtualService misconfiguration detected: destination host not found"),
        ]

        for offset, level, message in steps:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "application",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "pod": f"istio-proxy-{uuid.uuid4().hex[:8]}",
                "workload": "istio-proxy",
                "container": "istio-proxy",
                "level": level,
                "message": message,
                "labels": {"app": "istio-proxy", "env": "production"},
                "metrics": {
                    "mtls_failures": offset,
                    "circuit_breaker_state": 1 if offset >= 30 else 0,
                    "upstream_503_count": max(0, offset - 30),
                },
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        return logs
