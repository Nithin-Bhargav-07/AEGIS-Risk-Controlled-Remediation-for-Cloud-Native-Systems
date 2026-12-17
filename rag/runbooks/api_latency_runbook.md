---
title: API Latency Spike Remediation Runbook
incident_type: APILatencySpike
severity_level: SEV-1
cluster_scope: all
runbook_version: "3.1"
owner: platform-sre
last_updated: "2025-02-01"
---

# API Latency Spike Remediation Runbook

## Overview

API latency spikes manifest as p99 response times exceeding SLA thresholds. Common SLAs:
- `payment-prod`: p99 < 200ms, p50 < 50ms
- `customer-api-prod`: p99 < 500ms, p50 < 100ms
- Other: p99 < 1000ms

## Immediate Triage (First 5 Minutes)

```bash
# Check current replica count and pod status
kubectl get pods -n <namespace> -l app=<workload> -o wide

# Check HPA status — is autoscaling triggered?
kubectl get hpa -n <namespace>

# Check pod CPU and memory — are we resource-constrained?
kubectl top pods -n <namespace> -l app=<workload>

# Check recent events
kubectl get events -n <namespace> --sort-by='.lastTimestamp' | tail -20
```

## Latency Diagnosis Decision Tree

### Step 1: Identify Latency Source

```bash
# Check if upstream dependencies are slow (DB, external APIs)
kubectl logs <pod-name> -n <namespace> --tail=100 | grep -E "timeout|slow|connection|pool"

# Check ingress controller metrics
kubectl logs -n ingress-nginx <ingress-pod> --tail=100 | grep "upstream_response_time"

# Port-forward to check DB connection pool
kubectl exec -n <namespace> <pod-name> -- sh -c 'curl -s localhost:9090/metrics | grep db_pool'
```

### Step 2: Scale Out (Immediate Relief)

```bash
# Manual scale-out while investigating root cause
kubectl scale deployment/<name> -n <namespace> --replicas=<current*2>

# Or update HPA min replicas
kubectl patch hpa <hpa-name> -n <namespace> --type=json -p='[
  {"op": "replace", "path": "/spec/minReplicas", "value": 6}
]'

# Watch pods come up
kubectl get pods -n <namespace> -l app=<name> -w
```

### Step 3: Database Connection Pool Investigation

```bash
# Check DB connection pool exhaustion in logs
kubectl logs <pod-name> -n <namespace> --tail=200 | grep -E "pool|connection|timeout|waiting"

# If using PgBouncer — check pool stats
kubectl exec -n <namespace> <pgbouncer-pod> -- psql -U pgbouncer -p 6432 pgbouncer -c 'SHOW POOLS;'
kubectl exec -n <namespace> <pgbouncer-pod> -- psql -U pgbouncer -p 6432 pgbouncer -c 'SHOW STATS;'

# Increase pool size (emergency)
kubectl set env deployment/<name> -n <namespace> DB_POOL_SIZE=100

# Kill long-running queries on DB (connect via port-forward)
kubectl port-forward svc/postgres -n <namespace> 5432:5432
psql -h localhost -U <user> -d <db> -c "SELECT pid, now() - pg_stat_activity.query_start AS duration, query FROM pg_stat_activity WHERE (now() - pg_stat_activity.query_start) > interval '30 seconds';"
psql -h localhost -U <user> -d <db> -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE duration > interval '60 seconds';"
```

### Step 4: Check Recent Deployments (Potential Regression)

```bash
# Check deployment rollout history
kubectl rollout history deployment/<name> -n <namespace>

# If recent deployment is suspected cause — rollback
kubectl rollout undo deployment/<name> -n <namespace>
kubectl rollout status deployment/<name> -n <namespace>
```

### Step 5: Circuit Breaker Activation

If upstream is confirmed degraded and requests are piling up:

```bash
# Enable circuit breaker via feature flag environment variable
kubectl set env deployment/<name> -n <namespace> CIRCUIT_BREAKER_ENABLED=true CIRCUIT_BREAKER_THRESHOLD=50

# Alternatively, update Istio VirtualService to add timeout and retry
kubectl apply -f - <<EOF
apiVersion: networking.istio.io/v1alpha3
kind: VirtualService
metadata:
  name: <name>-vs
  namespace: <namespace>
spec:
  hosts: [<name>]
  http:
  - timeout: 3s
    retries:
      attempts: 2
      perTryTimeout: 1s
    route:
    - destination:
        host: <name>
EOF
```

## Escalation Criteria

- p99 > 2000ms for > 5 minutes on `payment-prod`: SEV-0 — page on-call immediately
- p99 > 5000ms on any cluster: escalate to on-call SRE
- Error rate > 5%: include engineering lead in incident
- Underlying DB issue: include DBA team

## SLA Breach Notification Protocol

1. Alert fires (Prometheus `HighAPILatency`)
2. On-call SRE acknowledged within 5 minutes
3. Status page updated within 10 minutes
4. Engineering lead briefed if > 15 minutes unresolved
5. Executive escalation if `payment-prod` > 30 minutes degraded

## Post-Fix Verification

```bash
# Monitor p99 latency recovery
watch -n 10 kubectl exec -n <namespace> <pod> -- curl -w "@curl-format.txt" -s -o /dev/null http://localhost:<port>/health

# Verify error rate dropped to baseline
kubectl exec -n <namespace> <pod> -- sh -c 'curl -s localhost:9090/metrics | grep http_requests_total'

# Scale back down to normal replicas after confirmed recovery
kubectl scale deployment/<name> -n <namespace> --replicas=<original>
```

## Prevention

- Configure HPA with predictive scaling for known traffic patterns
- Set up Prometheus alerts: `histogram_quantile(0.99, rate(http_request_duration_seconds_bucket[5m])) > 0.2`
- Implement circuit breakers at service mesh level (Istio/Linkerd)
- Conduct quarterly load tests to identify breaking points
- Tune DB connection pool sizes with VividDB or pgpool-II
