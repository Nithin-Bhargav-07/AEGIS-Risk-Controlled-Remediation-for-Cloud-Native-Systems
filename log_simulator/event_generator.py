"""
Generates Kubernetes Event objects and audit log entries.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone


class EventGenerator:
    """Generates realistic Kubernetes Event and audit log entries."""

    NORMAL_REASONS = ["Scheduled", "Pulled", "Created", "Started",
                      "ScalingReplicaSet", "SuccessfulCreate"]
    WARNING_REASONS = ["BackOff", "FailedScheduling", "Unhealthy", "OOMKilling",
                       "Evicted", "FailedMount", "NetworkNotReady", "FailedCreate",
                       "NodeNotReady", "EvictionThresholdMet"]

    def generate_event(
        self,
        cluster: str,
        namespace: str,
        kind: str,
        name: str,
        reason: str,
        message: str,
        event_type: str = "Normal",
        incident_id: str = None,
        incident_type: str = None,
        count: int = None,
    ) -> dict:
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "log_type": "kubernetes_event",
            "cluster": cluster,
            "namespace": namespace,
            "event": {
                "apiVersion": "v1",
                "kind": "Event",
                "metadata": {
                    "name": f"{name}.{uuid.uuid4().hex[:16]}",
                    "namespace": namespace,
                    "creationTimestamp": datetime.now(timezone.utc).isoformat(),
                },
                "involvedObject": {
                    "kind": kind,
                    "name": name,
                    "namespace": namespace,
                    "apiVersion": "v1",
                },
                "reason": reason,
                "message": message,
                "type": event_type,
                "count": count or random.randint(1, 50),
                "firstTimestamp": datetime.now(timezone.utc).isoformat(),
                "lastTimestamp": datetime.now(timezone.utc).isoformat(),
                "source": {
                    "component": "kubelet",
                    "host": f"node-{cluster[:8]}-01",
                },
            },
            "incident_id": incident_id,
            "incident_type": incident_type,
            "severity": None,
        }

    def generate_audit_log(
        self,
        cluster: str,
        user: str,
        verb: str,
        resource: str,
        namespace: str,
        success: bool = True,
        incident_id: str = None,
    ) -> dict:
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "log_type": "audit",
            "cluster": cluster,
            "audit": {
                "kind": "Event",
                "apiVersion": "audit.k8s.io/v1",
                "level": "RequestResponse",
                "auditID": str(uuid.uuid4()),
                "stage": "ResponseComplete",
                "requestURI": f"/api/v1/namespaces/{namespace}/{resource}",
                "verb": verb,
                "user": {
                    "username": user,
                    "groups": ["system:authenticated", "system:masters" if "admin" in user else "system:basic-user"],
                },
                "objectRef": {
                    "resource": resource,
                    "namespace": namespace,
                    "apiVersion": "v1",
                },
                "responseStatus": {
                    "code": 200 if success else 403,
                    "status": "Success" if success else "Failure",
                    "reason": "" if success else "Forbidden",
                    "message": "" if success else f"User {user} cannot {verb} {resource} in namespace {namespace}",
                },
                "requestReceivedTimestamp": datetime.now(timezone.utc).isoformat(),
                "stageTimestamp": datetime.now(timezone.utc).isoformat(),
            },
            "incident_id": incident_id,
            "incident_type": None,
            "severity": None,
        }

    def generate_deployment_event(
        self,
        cluster: str,
        namespace: str,
        deployment: str,
        event_subtype: str,
        replicas_desired: int,
        replicas_available: int,
        incident_id: str = None,
    ) -> dict:
        messages = {
            "progressing": f"ReplicaSet {deployment}-abc123 is progressing",
            "available": f"Deployment has minimum availability",
            "scaled_up": f"Scaled up replica set {deployment}-abc123 to {replicas_desired}",
            "scaled_down": f"Scaled down replica set {deployment}-abc123 to {replicas_available}",
            "rollout_paused": f"Deployment {deployment} paused",
        }
        return self.generate_event(
            cluster=cluster,
            namespace=namespace,
            kind="Deployment",
            name=deployment,
            reason="ScalingReplicaSet" if "scale" in event_subtype else "Progressing",
            message=messages.get(event_subtype, f"Deployment event: {event_subtype}"),
            event_type="Normal",
            incident_id=incident_id,
        )
