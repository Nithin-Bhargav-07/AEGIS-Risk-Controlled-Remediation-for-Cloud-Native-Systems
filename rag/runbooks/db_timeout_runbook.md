---
title: Database Connection Timeout Remediation Runbook
incident_type: DBTimeout
severity_level: SEV-1
cluster_scope: all
runbook_version: "2.5"
owner: platform-sre
last_updated: "2025-01-25"
---

# Database Connection Timeout Remediation Runbook

## Overview

Database timeouts manifest as connection pool exhaustion, slow query pile-up, or unreachable database endpoints. This can cascade rapidly into full service degradation.

Common patterns:
1. **Connection pool exhaustion**: Too many concurrent requests, pool fills, new requests timeout
2. **Slow query avalanche**: A long-running query blocks connections
3. **Database overload**: DB CPU/memory exhausted
4. **Network partition**: Pod can't reach DB endpoint

## Immediate Triage

```bash
# Check for DB timeout errors in application logs
kubectl logs <pod-name> -n <namespace> --tail=200 | grep -E "timeout|connection|pool|refused|FATAL"

# Check DB-related Prometheus metrics (if exposed)
kubectl exec -n <namespace> <pod-name> -- sh -c 'curl -s localhost:9090/metrics | grep -E "db_|pool_"'

# Check if DB service is reachable
kubectl exec -n <namespace> <pod-name> -- sh -c 'nc -zv <db-host> 5432 && echo "DB reachable" || echo "DB unreachable"'
```

## Connection Pool Exhaustion

### Immediate: Reduce Pool Pressure

```bash
# Identify services consuming most DB connections
kubectl exec -n <namespace> <pod-name> -- psql -h <db-host> -U <user> -d <db> \
  -c "SELECT client_addr, count(*) FROM pg_stat_activity GROUP BY client_addr ORDER BY count DESC;"

# Kill idle connections older than 10 minutes
kubectl exec -n <namespace> <pod-name> -- psql -h <db-host> -U <user> -d <db> \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE state = 'idle' AND query_start < now() - interval '10 minutes';"

# Increase connection pool size in application config
kubectl set env deployment/<name> -n <namespace> DB_POOL_MAX_SIZE=100 DB_POOL_TIMEOUT=30

# Force rolling restart to reset connections
kubectl rollout restart deployment/<name> -n <namespace>
```

## Slow Query Investigation

```bash
# Find long-running queries
kubectl exec -n <namespace> <pod-name> -- psql -h <db-host> -U <user> -d <db> -c "
SELECT
  pid, now() - query_start AS duration, state, query
FROM pg_stat_activity
WHERE state != 'idle'
  AND (now() - query_start) > interval '30 seconds'
ORDER BY duration DESC
LIMIT 20;"

# Check for locks blocking queries
kubectl exec -n <namespace> <pod-name> -- psql -h <db-host> -U <user> -d <db> -c "
SELECT
  blocked.pid, blocking.pid AS blocking_pid,
  blocked.query, blocking.query AS blocking_query
FROM pg_stat_activity blocked
JOIN pg_stat_activity blocking ON blocking.pid = ANY(pg_blocking_pids(blocked.pid));"

# Kill long-running query (careful — confirm query is safe to cancel)
kubectl exec -n <namespace> <pod-name> -- psql -h <db-host> -U <user> -d <db> \
  -c "SELECT pg_cancel_backend(<pid>);"
```

## Read Replica Failover

```bash
# Check if read replica is healthy
kubectl exec -n <namespace> <pod-name> -- sh -c 'nc -zv <replica-host> 5432'

# Update application to use read replica for read traffic
kubectl set env deployment/<name> -n <namespace> DB_READ_HOST=<replica-host>

# Verify application is using replica
kubectl logs <pod-name> -n <namespace> --tail=50 | grep "read_replica"
```

## Circuit Breaker Activation

When DB is confirmed degraded:

```bash
# Enable circuit breaker to prevent cascading failures
kubectl set env deployment/<name> -n <namespace> \
  DB_CIRCUIT_BREAKER_ENABLED=true \
  DB_CIRCUIT_BREAKER_THRESHOLD=50 \
  DB_CIRCUIT_BREAKER_TIMEOUT=30s
```

## Escalation Criteria

- DB unreachable for > 2 minutes on `payment-prod`: SEV-0 — page DBA + SRE
- Connection pool > 80% for > 5 minutes: escalate to DBA team
- Active transaction locks for > 2 minutes: escalate to DBA
- Read replica lag > 60 seconds: notify data team

## Prevention

- Size connection pools: `pool_size = (core_count × 2) + disk_count`
- Use PgBouncer in transaction mode for high-concurrency services
- Enable `statement_timeout` in PostgreSQL (e.g., `SET statement_timeout = '30s'`)
- Implement `pg_stat_statements` for slow query alerting
- Index analysis: `EXPLAIN ANALYZE` for queries > 100ms
