---
title: RBAC Unauthorized Access Remediation Runbook
incident_type: RBACUnauthorized
severity_level: SEV-2
cluster_scope: all
runbook_version: "1.5"
owner: security-sre
last_updated: "2025-01-18"
---

# RBAC Unauthorized Access Remediation Runbook

## Overview

RBAC (Role-Based Access Control) violations occur when a user, ServiceAccount, or CI/CD system attempts operations it is not authorized for. In production Kubernetes, this typically indicates:
1. Misconfigured ServiceAccount permissions (most common)
2. Overly broad RBAC from a CI/CD pipeline
3. Compromised credential attempting privilege escalation
4. Developer testing in production (policy violation)

## Immediate Triage

```bash
# Check audit logs for 403 patterns
kubectl get events -n <namespace> --field-selector type=Warning | grep -i unauthorized

# Search kube-apiserver audit log for RBAC failures
# (if audit logging is configured to a file)
grep '"code":403' /var/log/kubernetes/audit.log | tail -50 | jq '.user.username, .verb, .objectRef.resource'

# Check which ServiceAccount is causing issues
kubectl auth can-i --as=system:serviceaccount:<namespace>:<sa-name> get secrets -n <namespace>
kubectl auth can-i --as=system:serviceaccount:<namespace>:<sa-name> list pods --all-namespaces
```

## Permission Audit

```bash
# List all ClusterRoleBindings for the service account
kubectl get clusterrolebindings -o json | jq '.items[] | select(.subjects[]? | .name=="<sa-name>" and .namespace=="<namespace>")'

# List all RoleBindings in affected namespace
kubectl get rolebindings -n <namespace> -o yaml

# Check what permissions the ServiceAccount currently has
kubectl auth can-i --list --as=system:serviceaccount:<namespace>:<sa-name>

# Describe the bound ClusterRole or Role
kubectl get clusterrole <role-name> -o yaml
kubectl get role <role-name> -n <namespace> -o yaml
```

## Immediate Remediation

### Option 1: Revoke Overly Broad Permissions

```bash
# Remove a ClusterRoleBinding
kubectl delete clusterrolebinding <binding-name>

# Remove a RoleBinding
kubectl delete rolebinding <binding-name> -n <namespace>

# Apply least-privilege replacement
kubectl apply -f - <<EOF
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: <name>-minimal
  namespace: <namespace>
rules:
- apiGroups: [""]
  resources: ["configmaps"]
  verbs: ["get", "list"]
EOF
```

### Option 2: Rotate Compromised ServiceAccount Token

```bash
# Delete current SA token secret (Kubernetes will auto-create a new one)
kubectl delete secret <sa-token-secret-name> -n <namespace>

# Verify new token created
kubectl get secrets -n <namespace> | grep <sa-name>

# If using projected service account tokens, restart pods to pick up new token
kubectl rollout restart deployment/<name> -n <namespace>
```

### Option 3: Audit All ServiceAccount Usage

```bash
# Find all pods using the affected ServiceAccount
kubectl get pods --all-namespaces -o json | jq '.items[] | select(.spec.serviceAccountName=="<sa-name>") | .metadata.name, .metadata.namespace'

# Check if SA is used by CronJobs or Jobs
kubectl get cronjobs --all-namespaces -o json | jq '.items[] | select(.spec.jobTemplate.spec.template.spec.serviceAccountName=="<sa-name>")'
```

## Security Escalation Criteria

**Escalate to Security team immediately if**:
- Pattern suggests credential stuffing or brute force (> 50 failed attempts in 5 minutes)
- Unauthorized attempt to access `secrets` in `payment-prod` or `kube-system`
- Attempt to create or modify `ClusterRoleBindings` (privilege escalation)
- Unauthorized access to `etcd` namespace resources
- External IP in audit log (non-pod-network CIDR)

## Forensics Preservation

```bash
# Preserve audit log snapshot before any changes
kubectl get events -n <namespace> -o json > /tmp/events-$(date +%s).json

# Export audit logs from API server
kubectl logs -n kube-system -l component=kube-apiserver | grep '"code":403' > /tmp/403-events.log

# Document all rolebindings at time of incident
kubectl get rolebindings,clusterrolebindings --all-namespaces -o yaml > /tmp/rbac-snapshot.yaml
```

## Prevention

- Implement `OPA Gatekeeper` policies to prevent creation of wildcard ClusterRoleBindings
- Use `Audit Policy` to log all `secrets` access at `RequestResponse` level
- Rotate ServiceAccount tokens every 24 hours via projected token volumes
- Implement `NetworkPolicy` to restrict pod-to-API-server communication
- Run weekly RBAC audits with `rakkess` or `kubectl-who-can`
- Never use `cluster-admin` for application ServiceAccounts
