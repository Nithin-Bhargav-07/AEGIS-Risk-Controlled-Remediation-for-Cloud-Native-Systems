---
title: OOMKilled Container Remediation Runbook
incident_type: OOMKilled
severity_level: SEV-2
cluster_scope: all
runbook_version: "1.8"
owner: platform-sre
last_updated: "2025-01-20"
---

# OOMKilled Container Remediation Runbook

## Overview

OOMKilled occurs when a container's memory usage exceeds its configured `limits.memory`. The Linux OOM killer forcibly terminates the container (exit code 137 / SIGKILL). This is different from a memory leak — it can be a single spike or sustained growth.

## Immediate Triage

```bash
# Confirm OOMKilled
kubectl describe pod <pod-name> -n <namespace> | grep -A5 "Last State:"
# Should show: Reason: OOMKilled

# Check memory limits vs actual usage
kubectl top pod <pod-name> -n <namespace> --containers

# Check node memory pressure
kubectl top nodes

# Get current resource configuration
kubectl get pod <pod-name> -n <namespace> -o jsonpath='{.spec.containers[0].resources}'
```

## Diagnosis Decision Tree

### Is this a memory leak or a limit-too-low issue?

**Limit too low** (common): Application works fine but limit is misconfigured
- Memory usage at OOM kill time is near-exactly the limit
- No gradual growth pattern — usage was always near limit
- Fix: Increase `limits.memory`

**Memory leak** (requires code fix): Usage grows unbounded over time
- Memory climbs steadily over hours/days before OOM
- GC pauses increasing, live objects growing
- Fix: Rolling restart (temporary), then heap dump analysis + code fix

### Step 1: Determine Current Limits and Usage

```bash
# Get memory limit for affected container
kubectl get deployment <name> -n <namespace> -o jsonpath='{.spec.template.spec.containers[0].resources.limits.memory}'

# Get VPA recommendation (if VPA is installed)
kubectl get vpa <name> -n <namespace> -o jsonpath='{.status.recommendation.containerRecommendations}'

# View historical memory usage (requires metrics-server)
kubectl top pod --all-namespaces --sort-by=memory | head -20
```

### Step 2: Immediate Remediation — Increase Memory Limit

```bash
# Patch deployment to increase memory limit (double as starting point)
kubectl patch deployment <name> -n <namespace> --type=json -p='[
  {"op": "replace", "path": "/spec/template/spec/containers/0/resources/limits/memory", "value": "1Gi"},
  {"op": "replace", "path": "/spec/template/spec/containers/0/resources/requests/memory", "value": "512Mi"}
]'

# Watch rollout
kubectl rollout status deployment/<name> -n <namespace>

# Verify new pods are stable after 5 minutes
kubectl get pods -n <namespace> -l app=<name> --watch
```

### Step 3: Memory Leak Investigation (if pattern indicates leak)

```bash
# Enable heap dump via environment variable (JVM example)
kubectl set env deployment/<name> -n <namespace> \
  JAVA_OPTS="-XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=/tmp/heapdump.hprof"

# Copy heap dump from pod (after OOM, check /tmp/)
kubectl cp <namespace>/<pod-name>:/tmp/heapdump.hprof ./heapdump.hprof

# For Go/Python — enable pprof endpoint and profile
kubectl port-forward pod/<pod-name> -n <namespace> 6060:6060
curl http://localhost:6060/debug/pprof/heap > heap.prof

# Rolling restart as temporary relief
kubectl rollout restart deployment/<name> -n <namespace>
```

## Vertical Pod Autoscaler (VPA) Configuration

```yaml
# Apply VPA in Recommendation mode (safe — no automatic changes)
apiVersion: autoscaling.k8s.io/v1
kind: VerticalPodAutoscaler
metadata:
  name: <name>-vpa
  namespace: <namespace>
spec:
  targetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: <name>
  updatePolicy:
    updateMode: "Off"  # Recommendation only — apply manually
```

```bash
# View VPA recommendations
kubectl get vpa <name>-vpa -n <namespace> -o yaml | grep -A20 recommendation
```

## Escalation Criteria

- `payment-prod` cluster: escalate immediately to payments-sre
- OOMKill of a StatefulSet pod: escalate before restarting (potential data corruption)
- Repeated OOMKill every < 30 minutes: indicates memory leak requiring code fix
- Memory limit already > 4GiB and still OOMKilling: escalate for architectural review

## Post-Fix Verification

```bash
# Monitor memory usage for 30 minutes after limit increase
watch -n 30 kubectl top pod -n <namespace> -l app=<name>

# Verify no OOMKilled events in last hour
kubectl get events -n <namespace> --field-selector reason=OOMKilling --sort-by='.lastTimestamp'

# Check container restarts are zero
kubectl get pods -n <namespace> -l app=<name> -o custom-columns='POD:.metadata.name,RESTARTS:.status.containerStatuses[0].restartCount'
```

## Prevention

- Enable VPA in recommendation mode on all non-critical workloads
- Set memory requests = 70% of typical usage, limits = 150% of requests
- Configure `resources.requests` (affects scheduling) separately from `limits` (affects OOM)
- Add Prometheus alert: `container_memory_usage_bytes / container_spec_memory_limit_bytes > 0.85`
- For JVM: set `-Xmx` to 75% of container limit to prevent OOM before JVM can GC
