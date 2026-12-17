---
title: CrashLoopBackOff Remediation Runbook
incident_type: CrashLoopBackOff
severity_level: SEV-2
cluster_scope: all
runbook_version: "2.3"
owner: platform-sre
last_updated: "2025-01-15"
---

# CrashLoopBackOff Remediation Runbook

## Overview

CrashLoopBackOff occurs when a container repeatedly crashes and Kubernetes applies an exponential back-off delay (10s → 20s → 40s → 80s → 5m max) between restart attempts. This runbook covers root cause identification, immediate remediation, and prevention.

## Immediate Triage (First 5 Minutes)

### Step 1: Gather Diagnostic Information

```bash
# Get pod status — focus on RESTARTS column
kubectl get pods -n <namespace> -l app=<workload> -o wide

# Describe pod for full event history
kubectl describe pod <pod-name> -n <namespace>

# Get current logs (if pod is briefly running)
kubectl logs <pod-name> -n <namespace> --container <container> --tail=200

# CRITICAL: Get previous container logs — shows the crash reason
kubectl logs <pod-name> -n <namespace> --container <container> --previous --tail=200

# Check events in the namespace
kubectl get events -n <namespace> --sort-by='.lastTimestamp' | tail -30
```

### Step 2: Decode Exit Code

| Exit Code | Signal    | Root Cause                         | Action                                |
|-----------|-----------|------------------------------------|---------------------------------------|
| 0         | —         | Process exited cleanly             | Check CMD/ENTRYPOINT configuration    |
| 1         | —         | Application error                  | Check application logs for exception  |
| 2         | —         | Misuse of shell builtin            | Check startup script                  |
| 137       | SIGKILL   | OOM kill or docker stop            | Check memory limits, increase         |
| 139       | SIGSEGV   | Segmentation fault                 | Application bug — escalate to dev     |
| 143       | SIGTERM   | Graceful shutdown timeout          | Fix pre-stop hook or increase timeout |

## Common Root Causes and Fixes

### Root Cause 1: Missing Environment Variables

**Detection**: Logs contain `missing required env var`, `KeyError`, `undefined: DATABASE_URL`

```bash
# List all env vars the container uses
kubectl exec -n <namespace> <running-pod> -- env | sort

# Check ConfigMap content
kubectl get configmap <config-name> -n <namespace> -o yaml

# Check secret keys (not values)
kubectl get secret <secret-name> -n <namespace> -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}'

# Fix: Add missing env var to deployment
kubectl set env deployment/<name> DATABASE_URL=postgresql://... -n <namespace>

# Verify rollout
kubectl rollout status deployment/<name> -n <namespace>
```

### Root Cause 2: Liveness Probe Misconfiguration

**Detection**: `Liveness probe failed`, `Readiness probe failed`, `HTTP probe failed with statuscode: 500`

```bash
# Check probe configuration
kubectl get deployment <name> -n <namespace> -o jsonpath='{.spec.template.spec.containers[0].livenessProbe}'

# Increase initialDelaySeconds for slow-starting applications
kubectl patch deployment <name> -n <namespace> --type=json -p='[{
  "op": "replace",
  "path": "/spec/template/spec/containers/0/livenessProbe/initialDelaySeconds",
  "value": 60
}]'

# Temporarily disable probe to diagnose
kubectl patch deployment <name> -n <namespace> --type=json \
  -p='[{"op": "remove", "path": "/spec/template/spec/containers/0/livenessProbe"}]'
```

### Root Cause 3: Configuration or Image Issues

**Detection**: `ImagePullBackOff`, `invalid configuration`, `error parsing config`

```bash
# Check image name and tag
kubectl get deployment <name> -n <namespace> -o jsonpath='{.spec.template.spec.containers[0].image}'

# Rollback to last known good deployment
kubectl rollout undo deployment/<name> -n <namespace>
kubectl rollout status deployment/<name> -n <namespace>

# View rollout history
kubectl rollout history deployment/<name> -n <namespace>
```

### Root Cause 4: Resource Constraints (OOM at Startup)

**Detection**: Exit code 137, `OOMKilled`

```bash
# Check resource limits
kubectl get deployment <name> -n <namespace> -o jsonpath='{.spec.template.spec.containers[0].resources}'

# Increase memory limit
kubectl patch deployment <name> -n <namespace> --type=json -p='[{
  "op": "replace",
  "path": "/spec/template/spec/containers/0/resources/limits/memory",
  "value": "1Gi"
}]'
```

## Escalation Criteria

**Escalate immediately if**:
- `cluster == payment-prod` — any CrashLoop, regardless of restart count
- Restart count > 10 within 15 minutes
- Multiple pods crashing simultaneously (indicates config/infrastructure issue)
- Exit code 139 (SIGSEGV) — requires developer involvement
- Crash affects >20% of pods in the deployment

**Escalation path**:
1. `payment-prod` → payments-sre PagerDuty → on-call engineer
2. Other clusters → platform-sre Slack `#k8s-incidents` → incident commander

## Post-Fix Verification

```bash
# Watch pod restarts stabilize
kubectl get pods -n <namespace> -l app=<workload> -w

# Confirm restart count is not increasing (wait 5 minutes)
kubectl get pods -n <namespace> -o custom-columns='POD:.metadata.name,RESTARTS:.status.containerStatuses[0].restartCount'

# Verify application health endpoint
kubectl exec -n <namespace> <pod-name> -- curl -sf localhost:<port>/health
```

## Prevention

- Set `startupProbe` for slow-starting applications (more lenient than liveness)
- Use `resources.requests` and `resources.limits` to prevent OOM scenarios
- Set `terminationGracePeriodSeconds` appropriately for the workload
- Test with minimal replica count before production rollout
- Enable PodDisruptionBudget to prevent simultaneous crashes during maintenance
