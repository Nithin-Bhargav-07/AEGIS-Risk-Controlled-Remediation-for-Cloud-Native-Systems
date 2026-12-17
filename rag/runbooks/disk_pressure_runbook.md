---
title: Node Disk Pressure Remediation Runbook
incident_type: DiskPressure
severity_level: SEV-2
cluster_scope: all
runbook_version: "2.0"
owner: platform-sre
last_updated: "2025-01-10"
---

# Node Disk Pressure Remediation Runbook

## Overview

Node disk pressure occurs when a node's disk usage approaches the kubelet eviction threshold. At 85% (`imagefs.available < 15%`), pods may be evicted. At 95%, new pod scheduling is blocked and the node is tainted with `node.kubernetes.io/disk-pressure`.

Kubelet eviction thresholds (default):
- Soft: `nodefs.available < 10%` (5-minute grace period)
- Hard: `nodefs.available < 5%` (immediate eviction)

## Immediate Triage

```bash
# Identify affected nodes
kubectl get nodes -o custom-columns='NODE:.metadata.name,STATUS:.status.conditions[-1].type,DISK:.status.conditions[-1].reason' | grep -i disk

# Describe node for disk condition details
kubectl describe node <node-name> | grep -A5 "Conditions:"

# SSH to node and check disk usage breakdown
ssh <node-name>
df -h
du -sh /var/lib/docker/* | sort -rh | head -20
du -sh /var/log/* | sort -rh | head -10
du -sh /var/lib/kubelet/* | sort -rh | head -10
```

## Emergency Cleanup Procedures

### Step 1: Clean Docker/containerd Image Cache

```bash
# Remove unused images (safe — only removes untagged/unreferenced)
ssh <node-name> "docker image prune -f"
# Or for containerd:
ssh <node-name> "crictl rmi --prune"

# Remove stopped containers
ssh <node-name> "docker container prune -f"

# Check space recovered
df -h /var/lib/docker
```

### Step 2: Rotate and Compress Application Logs

```bash
# Find largest log files on node
ssh <node-name> "find /var/log/pods -name '*.log' -size +100M | sort -rh | head -10"

# Force log rotation for pods exceeding container log max size
kubectl delete pod <high-log-pod> -n <namespace>  # Pod will restart with fresh logs

# Truncate logs as emergency measure (CAUTION — destructive)
# ssh <node-name> "truncate -s 0 /var/log/pods/<namespace>_<pod>_<uid>/<container>/0.log"

# Configure container log rotation in kubelet
# Edit /var/lib/kubelet/config.yaml: containerLogMaxSize: "50Mi", containerLogMaxFiles: 3
```

### Step 3: Expand Node Disk (Cloud Provider)

```bash
# AWS: Resize EBS volume (requires node restart)
aws ec2 modify-volume --volume-id <vol-id> --size 1000

# After resize, expand filesystem on node
ssh <node-name> "sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1"

# GCP: Resize persistent disk
gcloud compute disks resize <disk-name> --size=1000GB --zone=<zone>
```

### Step 4: Drain and Evacuate Node

If disk is unrecoverable in the short term:

```bash
# Cordon node to prevent new scheduling
kubectl cordon <node-name>

# Drain — evict all pods (respects PodDisruptionBudgets)
kubectl drain <node-name> --ignore-daemonsets --delete-emptydir-data --grace-period=60

# After disk resolved, uncordon
kubectl uncordon <node-name>
```

### Step 5: PVC Expansion (if application data consuming disk)

```bash
# Check PVC sizes
kubectl get pvc -n <namespace> -o custom-columns='NAME:.metadata.name,CAPACITY:.spec.resources.requests.storage,STATUS:.status.phase'

# Expand PVC (StorageClass must support allowVolumeExpansion: true)
kubectl patch pvc <pvc-name> -n <namespace> --type=json -p='[
  {"op": "replace", "path": "/spec/resources/requests/storage", "value": "100Gi"}
]'

# Wait for expansion
kubectl get pvc <pvc-name> -n <namespace> -w
```

## Escalation Criteria

- Disk > 95% on `payment-prod` nodes: immediate escalation
- Disk at 99% with no quick fix available: cordon + drain immediately
- Disk pressure causing pod evictions on critical namespaces: escalate

## Prevention

- Set `containerLogMaxSize: 50Mi` and `containerLogMaxFiles: 3` in kubelet config
- Enable `ClusterAutoscaler` to add nodes before disk pressure
- Implement log shipping to object storage (S3/GCS) rather than local disk
- Use `LimitRange` to enforce `ephemeral-storage` limits on pods
- Monitor with: `node_filesystem_avail_bytes / node_filesystem_size_bytes < 0.20`
