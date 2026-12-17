"""
RBAC Unauthorized Access Scenario.

Timeline:
  T+0s    ServiceAccount attempts privileged API call
  T+1s    403 Forbidden returned by kube-apiserver
  T+5s    Repeated unauthorized attempts — brute-force pattern
  T+15s   Audit log pattern: systematic resource enumeration
  T+30s   Security alert triggered: suspicious RBAC activity

Root Cause: Misconfigured ClusterRoleBinding, compromised ServiceAccount, CI/CD misconfiguration.
Expected Severity: SEV-2 (SEV-1 if in payment-prod due to PCI-DSS).
Expected Remediation: Revoke SA token, audit RBAC, apply least-privilege policy.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone, timedelta


class RBACUnauthorizedScenario:
    INCIDENT_TYPE = "RBACUnauthorized"
    BASE_SEVERITY = "SEV-2"

    def __init__(self, cluster: str, incident_id: str):
        self.cluster = cluster
        self.incident_id = incident_id
        self.namespace = "payments" if cluster == "payment-prod" else "customer-api"
        self.severity = "SEV-1" if cluster == "payment-prod" else self.BASE_SEVERITY
        self.bad_sa = f"ci-runner-{uuid.uuid4().hex[:6]}"

    async def generate_logs(self) -> list[dict]:
        base_time = datetime.now(timezone.utc)
        logs = []

        unauthorized_attempts = [
            (0,  "get",    "secrets",               f"User {self.bad_sa} cannot get secrets in namespace {self.namespace}"),
            (1,  "list",   "pods",                  f"User {self.bad_sa} cannot list pods in namespace {self.namespace}"),
            (3,  "create", "clusterrolebindings",   f"User {self.bad_sa} cannot create clusterrolebindings at cluster scope"),
            (7,  "patch",  "deployments",           f"User {self.bad_sa} cannot patch deployments in namespace {self.namespace}"),
            (12, "delete", "serviceaccounts",       f"User {self.bad_sa} cannot delete serviceaccounts in namespace {self.namespace}"),
        ]

        for offset, verb, resource, message in unauthorized_attempts:
            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": (base_time + timedelta(seconds=offset)).isoformat(),
                "log_type": "audit",
                "cluster": self.cluster,
                "namespace": self.namespace,
                "audit": {
                    "kind": "Event",
                    "apiVersion": "audit.k8s.io/v1",
                    "level": "RequestResponse",
                    "auditID": str(uuid.uuid4()),
                    "stage": "ResponseComplete",
                    "requestURI": f"/api/v1/namespaces/{self.namespace}/{resource}",
                    "verb": verb,
                    "user": {"username": self.bad_sa, "groups": ["system:serviceaccounts"]},
                    "objectRef": {"resource": resource, "namespace": self.namespace},
                    "responseStatus": {
                        "code": 403,
                        "status": "Failure",
                        "reason": "Forbidden",
                        "message": message,
                    },
                },
                "level": "ERROR",
                "message": f"RBAC: {message}",
                "metrics": {"unauthorized_attempts": offset + 1},
                "incident_id": self.incident_id,
                "incident_type": self.INCIDENT_TYPE,
                "severity": self.severity,
            })

        # Security alert
        logs.append({
            "log_id": str(uuid.uuid4()),
            "timestamp": (base_time + timedelta(seconds=30)).isoformat(),
            "log_type": "prometheus_alert",
            "cluster": self.cluster,
            "alert_name": "SuspiciousRBACActivity",
            "alert_severity": "warning",
            "state": "firing",
            "labels": {"cluster": self.cluster, "namespace": self.namespace,
                       "service_account": self.bad_sa},
            "annotations": {
                "summary": f"Suspicious RBAC activity from ServiceAccount {self.bad_sa}",
                "description": "Multiple 403 Forbidden responses detected — possible unauthorized access attempt",
                "runbook_url": "https://runbooks.aegis.internal/rbac-unauthorized",
            },
            "incident_id": self.incident_id,
            "incident_type": self.INCIDENT_TYPE,
            "severity": self.severity,
        })

        return logs
