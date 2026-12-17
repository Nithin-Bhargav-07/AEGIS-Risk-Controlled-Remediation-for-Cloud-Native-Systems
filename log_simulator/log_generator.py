"""
Generates realistic structured JSON Kubernetes logs, Kubernetes events, node metrics,
pod metrics, deployment events, audit logs, ingress logs, and Prometheus-style alerts.
"""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timezone
from typing import Any

from faker import Faker

fake = Faker()

CLUSTER_WORKLOADS: dict[str, list[tuple[str, str]]] = {
    "payment-prod": [
        ("payment-service", "payments"),
        ("fraud-detector", "fraud-detection"),
        ("ledger-api", "ledger"),
        ("payment-gateway", "gateway"),
    ],
    "customer-api-prod": [
        ("customer-api", "customer-api"),
        ("auth-service", "auth"),
        ("profile-service", "profile"),
        ("notification-worker", "notifications"),
    ],
    "analytics-prod": [
        ("analytics-api", "analytics"),
        ("etl-worker", "etl"),
        ("report-generator", "reporting"),
        ("spark-operator", "spark"),
    ],
    "monitoring-cluster": [
        ("prometheus", "monitoring"),
        ("grafana", "monitoring"),
        ("alertmanager", "alerting"),
        ("loki", "logging"),
    ],
    "ml-serving-prod": [
        ("triton-inference", "inference"),
        ("feature-server", "feature-store"),
        ("model-registry", "model-registry"),
        ("inference-gateway", "inference"),
    ],
}

CLUSTER_NODES: dict[str, list[str]] = {
    "payment-prod": ["node-payment-01", "node-payment-02", "node-payment-03"],
    "customer-api-prod": ["node-custapi-01", "node-custapi-02"],
    "analytics-prod": ["node-analytics-01", "node-analytics-02", "node-analytics-03"],
    "monitoring-cluster": ["node-monitoring-01"],
    "ml-serving-prod": ["node-ml-01", "node-ml-02", "node-ml-03"],
}

NORMAL_MSG_TEMPLATES = [
    "Request processed successfully in {ms}ms",
    "Health check passed — status: 200 OK",
    "Cache hit for key user:{user_id}",
    "Database query completed in {ms}ms — rows: {rows}",
    "gRPC call to {service} completed: OK",
    "JWT token validated for sub:{user_id}",
    "Batch job step {step}/10 completed",
    "Metrics scraped by Prometheus — {metrics_count} time series",
    "Configuration reloaded — no changes detected",
    "Circuit breaker state: CLOSED — failure rate: {rate}%",
    "Rate limiter: {current}/500 requests in current window",
    "Reconcile loop completed for {workload}",
    "Leader election: this instance holds the lease",
    "Liveness probe passed — /healthz returned 200",
    "Readiness probe passed — /readyz returned 200",
    "Outgoing connection to {service}:{port} established",
    "Cache eviction triggered — LRU policy applied",
    "TLS certificate valid — expires in {days} days",
    "Async job enqueued — queue depth: {depth}",
]


class LogGenerator:
    """
    Generates realistic normal and anomalous Kubernetes log entries.
    Supports: application logs, kubernetes events, node metrics, pod metrics,
    deployment events, audit logs, ingress logs, Prometheus alerts.
    """

    def generate_normal_batch(self, cluster: str, count: int = 5) -> list[dict]:
        logs = []
        for _ in range(count):
            workload_name, namespace = random.choice(
                CLUSTER_WORKLOADS.get(cluster, [("unknown-service", "default")])
            )
            node = random.choice(CLUSTER_NODES.get(cluster, ["node-01"]))
            pod_suffix = uuid.uuid4().hex[:8]
            rs_suffix = uuid.uuid4().hex[:5]

            template = random.choice(NORMAL_MSG_TEMPLATES)
            msg = template.format(
                ms=random.randint(2, 80),
                user_id=uuid.uuid4().hex[:12],
                rows=random.randint(0, 500),
                service=f"{workload_name}-svc",
                step=random.randint(1, 9),
                metrics_count=random.randint(100, 5000),
                rate=round(random.uniform(0.0, 2.5), 2),
                current=random.randint(10, 490),
                workload=workload_name,
                port=random.choice([5432, 6379, 9092, 3306, 443]),
                days=random.randint(30, 365),
                depth=random.randint(0, 50),
            )

            logs.append({
                "log_id": str(uuid.uuid4()),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "log_type": "application",
                "cluster": cluster,
                "namespace": namespace,
                "node": node,
                "pod": f"{workload_name}-{rs_suffix}-{pod_suffix}",
                "workload": workload_name,
                "container": workload_name,
                "level": random.choices(
                    ["INFO", "DEBUG", "WARN", "ERROR"],
                    weights=[65, 20, 12, 3]
                )[0],
                "message": msg,
                "labels": {
                    "app": workload_name,
                    "env": "production",
                    "version": f"v{random.randint(1,3)}.{random.randint(0,9)}.{random.randint(0,20)}",
                },
                "metrics": {
                    "cpu_millicores": random.randint(50, 400),
                    "memory_mib": random.randint(128, 1024),
                    "request_rate": round(random.uniform(10.0, 200.0), 2),
                    "error_rate": round(random.uniform(0.0, 0.02), 4),
                    "p99_latency_ms": random.randint(5, 80),
                },
                "incident_id": None,
                "incident_type": None,
                "severity": None,
            })
        return logs

    def generate_node_metric(self, cluster: str) -> dict:
        node = random.choice(CLUSTER_NODES.get(cluster, ["node-01"]))
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "log_type": "node_metric",
            "cluster": cluster,
            "node": node,
            "metrics": {
                "cpu_cores_total": 16,
                "cpu_cores_used": round(random.uniform(2.0, 14.0), 2),
                "cpu_percent": round(random.uniform(15.0, 85.0), 2),
                "memory_gib_total": 64,
                "memory_gib_used": round(random.uniform(10.0, 55.0), 2),
                "memory_percent": round(random.uniform(15.0, 85.0), 2),
                "disk_gib_total": 500,
                "disk_gib_used": round(random.uniform(50.0, 400.0), 2),
                "disk_percent": round(random.uniform(10.0, 80.0), 2),
                "network_rx_mbps": round(random.uniform(10.0, 500.0), 2),
                "network_tx_mbps": round(random.uniform(5.0, 300.0), 2),
                "pod_count": random.randint(10, 110),
                "condition_ready": True,
                "condition_memory_pressure": False,
                "condition_disk_pressure": False,
                "condition_pid_pressure": False,
            },
            "incident_id": None,
            "incident_type": None,
            "severity": None,
        }

    def generate_ingress_log(self, cluster: str) -> dict:
        workload_name, namespace = random.choice(
            CLUSTER_WORKLOADS.get(cluster, [("unknown-service", "default")])
        )
        status_choices = [200, 200, 200, 200, 301, 400, 403, 404, 429, 500, 502, 503]
        status = random.choice(status_choices)
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "log_type": "ingress",
            "cluster": cluster,
            "namespace": namespace,
            "ingress": {
                "method": random.choice(["GET", "POST", "PUT", "DELETE", "PATCH"]),
                "path": random.choice(["/api/v1/users", "/api/v1/payments", "/health", "/metrics",
                                       "/api/v2/orders", "/graphql"]),
                "status_code": status,
                "upstream": f"{workload_name}.{namespace}.svc.cluster.local",
                "latency_ms": random.randint(5, 2000 if status >= 500 else 200),
                "bytes_sent": random.randint(256, 65536),
                "remote_addr": fake.ipv4(),
                "user_agent": fake.user_agent(),
            },
            "incident_id": None,
            "incident_type": None,
            "severity": None,
        }

    def generate_prometheus_alert(self, cluster: str, alert_name: str,
                                   severity: str, labels: dict,
                                   incident_id: str = None,
                                   incident_type: str = None) -> dict:
        return {
            "log_id": str(uuid.uuid4()),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "log_type": "prometheus_alert",
            "cluster": cluster,
            "alert_name": alert_name,
            "alert_severity": severity,
            "state": "firing",
            "labels": {**labels, "cluster": cluster, "severity": severity},
            "annotations": {
                "summary": f"{alert_name} firing on {cluster}",
                "description": f"Alert {alert_name} has been active for > 5 minutes",
                "runbook_url": f"https://runbooks.aegis.internal/{alert_name.lower()}",
            },
            "starts_at": datetime.now(timezone.utc).isoformat(),
            "incident_id": incident_id,
            "incident_type": incident_type,
            "severity": None,
        }
