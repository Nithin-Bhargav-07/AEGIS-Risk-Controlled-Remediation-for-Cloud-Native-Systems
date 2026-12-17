# Local Kubernetes testbed (kind)

This directory provisions the AEGIS testbed on a laptop:

- **3-node kind cluster** (`aegis`: one control plane + two workers) — `cluster.yaml`
- **Namespaces** for the control plane, workload, observability, and fault injection — `namespaces.yaml`
- **OPA/Gatekeeper** constraint template and constraint mirroring
  `aegis/policy/policies/aegis.rego` — `gatekeeper/`
- **Online Boutique** workload, **kube-prometheus-stack**, **Loki**, **OpenTelemetry
  Collector**, and **Chaos Mesh** installed by `setup.sh` from pinned upstream charts

## Quick start

```bash
# create cluster + namespaces + Gatekeeper policy
make cluster

# install the workload, observability, and chaos stack
./deploy/kind/setup.sh observability
./deploy/kind/setup.sh chaos
./deploy/kind/setup.sh app

# tear everything down
make cluster-down
```

Or run everything at once:

```bash
./deploy/kind/setup.sh all
```

Requirements: `kind`, `kubectl`, `helm` (Docker Desktop running with ~6 GB free).
All chart and manifest versions are pinned in `setup.sh` and can be overridden
through environment variables.

## What `setup.sh` installs

| Stage | Components |
|---|---|
| `cluster` | kind cluster from `cluster.yaml` |
| `namespaces` | `aegis-system`, `online-boutique`, `monitoring`, `chaos-mesh` |
| `gatekeeper` | Gatekeeper Helm chart, `AegisRemediationPolicy` ConstraintTemplate, `aegis-remediation-policy` Constraint |
| `observability` | kube-prometheus-stack (Prometheus + Grafana + Alertmanager), Loki, OpenTelemetry Collector |
| `chaos` | Chaos Mesh CRDs and controllers |
| `app` | Online Boutique microservices in `online-boutique` |

## How the Gatekeeper policy is applied

The deterministic policy lives outside the agents and outside the application.
Every remediation proposed for execution is materialised as a `ConfigMap` in
`aegis-system` carrying `aegis.io/*` annotations (action, verb, cluster,
severity, risk level, healthy-baseline, change-freeze, approved). The
ConstraintTemplate evaluates those annotations and rejects:

- `HIGH` risk actions without `aegis.io/approved: "true"`
- state-changing actions on `payment-prod` at `SEV-0`/`SEV-1` without approval
- disruptive actions on a healthy baseline without approval
- disruptive actions in `kube-system` / `kube-public`
- state-changing actions during a change freeze without approval

A `noop` / read-only verb is always allowed. This mirrors the built-in
evaluator in `aegis/policy/engine.py` and the Rego package in
`aegis/policy/policies/aegis.rego`.

Example denied remediation:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: remediation-inc-001
  namespace: aegis-system
  annotations:
    aegis.io/remediation: "true"
    aegis.io/action: "kubectl rollout restart deployment/checkout"
    aegis.io/verb: "restart"
    aegis.io/cluster: "payment-prod"
    aegis.io/severity: "SEV-1"
    aegis.io/risk-level: "MEDIUM"
    aegis.io/approved: "false"
```

Gatekeeper will reject it with
`AEGIS remediation policy denied: critical_cluster_requires_approval`.

## Pointing the collectors at the cluster

```bash
kubectl --namespace monitoring port-forward svc/kube-prometheus-stack-prometheus 9090:9090 &
kubectl --namespace monitoring port-forward svc/loki 3100:3100 &
```

Then set:

```dotenv
PROMETHEUS_URL=http://localhost:9090
LOKI_URL=http://localhost:3100
```

The collectors in `aegis/telemetry/` use these endpoints; no credentials are
required for the local kind deployment.
