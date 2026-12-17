#!/usr/bin/env bash
# Provision the AEGIS testbed on kind.
#
# Usage:
#   ./deploy/kind/setup.sh [cluster|namespaces|gatekeeper|observability|chaos|app|all]
#
# Every tool invocation is idempotent so individual stages can be re-run.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLUSTER_NAME="${CLUSTER_NAME:-aegis}"

GATEKEEPER_VERSION="${GATEKEEPER_VERSION:-3.18.0}"
KUBE_PROMETHEUS_VERSION="${KUBE_PROMETHEUS_VERSION:-65.1.0}"
LOKI_VERSION="${LOKI_VERSION:-6.18.0}"
OTEL_COLLECTOR_VERSION="${OTEL_COLLECTOR_VERSION:-0.108.0}"
CHAOS_MESH_VERSION="${CHAOS_MESH_VERSION:-2.7.2}"
ONLINE_BOUTIQUE_VERSION="${ONLINE_BOUTIQUE_VERSION:-v0.10.2}"

log() { printf '\n==> %s\n' "$*"; }
require() {
  for tool in "$@"; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      echo "error: required tool '$tool' is not installed" >&2
      exit 1
    fi
  done
}

stage_cluster() {
  require kind kubectl
  if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER_NAME"; then
    log "Creating kind cluster '$CLUSTER_NAME'"
    kind create cluster --name "$CLUSTER_NAME" --config "$HERE/cluster.yaml"
  else
    log "kind cluster '$CLUSTER_NAME' already exists"
  fi
  kubectl config use-context "kind-$CLUSTER_NAME"
}

stage_namespaces() {
  require kubectl
  log "Applying namespaces"
  kubectl apply -f "$HERE/namespaces.yaml"
}

stage_gatekeeper() {
  require helm kubectl
  log "Installing OPA/Gatekeeper ${GATEKEEPER_VERSION}"
  helm repo add gatekeeper https://open-policy-agent.github.io/gatekeeper/charts >/dev/null
  helm repo update gatekeeper >/dev/null
  helm upgrade --install gatekeeper gatekeeper/gatekeeper \
    --namespace gatekeeper-system --create-namespace \
    --version "${GATEKEEPER_VERSION}" \
    --set replicas=1 --wait

  log "Applying AEGIS ConstraintTemplate and Constraint"
  kubectl apply -f "$HERE/gatekeeper/constraint-template.yaml"
  # Give the template controller a moment to materialise the CRD.
  kubectl wait --for=condition=Established \
    crd/aegisremediationpolicies.constraints.gatekeeper.sh --timeout=120s
  kubectl apply -f "$HERE/gatekeeper/constraint.yaml"
}

stage_observability() {
  require helm kubectl
  log "Installing kube-prometheus-stack ${KUBE_PROMETHEUS_VERSION}"
  helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
  helm repo add grafana https://grafana.github.io/helm-charts >/dev/null
  helm repo add open-telemetry https://open-telemetry.github.io/opentelemetry-helm-charts >/dev/null
  helm repo update >/dev/null

  helm upgrade --install kube-prometheus-stack prometheus-community/kube-prometheus-stack \
    --namespace monitoring --create-namespace \
    --version "${KUBE_PROMETHEUS_VERSION}" \
    --set prometheus.prometheusSpec.serviceMonitorSelectorNilUsesHelmValues=false \
    --set grafana.adminPassword=aegis-local \
    --wait --timeout 10m

  log "Installing Grafana Loki ${LOKI_VERSION}"
  helm upgrade --install loki grafana/loki \
    --namespace monitoring \
    --version "${LOKI_VERSION}" \
    --set deploymentMode=SingleBinary \
    --set loki.auth_enabled=false \
    --wait --timeout 10m

  log "Installing OpenTelemetry Collector ${OTEL_COLLECTOR_VERSION}"
  helm upgrade --install otel-collector open-telemetry/opentelemetry-collector \
    --namespace monitoring \
    --version "${OTEL_COLLECTOR_VERSION}" \
    --set mode=deployment \
    --wait --timeout 5m
}

stage_chaos() {
  require helm kubectl
  log "Installing Chaos Mesh ${CHAOS_MESH_VERSION}"
  helm repo add chaos-mesh https://charts.chaos-mesh.org >/dev/null
  helm repo update chaos-mesh >/dev/null
  helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh \
    --namespace chaos-mesh --create-namespace \
    --version "${CHAOS_MESH_VERSION}" \
    --set chaosDaemon.runtime=containerd \
    --set chaosDaemon.socketPath=/run/containerd/containerd.sock \
    --set dashboard.create=false \
    --wait --timeout 10m
}

stage_app() {
  require kubectl
  log "Deploying Online Boutique ${ONLINE_BOUTIQUE_VERSION}"
  kubectl apply -n online-boutique -f \
    "https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/${ONLINE_BOUTIQUE_VERSION}/release/kubernetes-manifests.yaml"
}

stage="${1:-all}"
case "$stage" in
  cluster)       stage_cluster ;;
  namespaces)    stage_namespaces ;;
  gatekeeper)    stage_gatekeeper ;;
  observability) stage_observability ;;
  chaos)         stage_chaos ;;
  app)           stage_app ;;
  all)
    stage_cluster
    stage_namespaces
    stage_gatekeeper
    stage_observability
    stage_chaos
    stage_app
    ;;
  *)
    echo "usage: $0 [cluster|namespaces|gatekeeper|observability|chaos|app|all]" >&2
    exit 2
    ;;
esac
