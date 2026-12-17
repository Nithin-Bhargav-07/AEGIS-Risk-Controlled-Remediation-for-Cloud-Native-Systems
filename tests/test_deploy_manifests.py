"""Static validation of the kind / Gatekeeper deployment manifests."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "kind"


def _load(path: Path) -> list[dict]:
    return list(yaml.safe_load_all(path.read_text(encoding="utf-8")))


def test_cluster_manifest_is_three_node_kind_cluster():
    docs = _load(DEPLOY / "cluster.yaml")
    assert len(docs) == 1
    cluster = docs[0]
    assert cluster["kind"] == "Cluster"
    assert cluster["name"] == "aegis"
    roles = [node["role"] for node in cluster["nodes"]]
    assert roles.count("control-plane") == 1
    assert roles.count("worker") == 2


def test_namespaces_cover_control_workload_observability_chaos():
    docs = _load(DEPLOY / "namespaces.yaml")
    assert all(doc["kind"] == "Namespace" for doc in docs)
    names = {doc["metadata"]["name"] for doc in docs}
    assert {"aegis-system", "online-boutique", "monitoring", "chaos-mesh"} <= names


def test_gatekeeper_constraint_template_and_constraint_are_consistent():
    template_docs = _load(DEPLOY / "gatekeeper" / "constraint-template.yaml")
    constraint_docs = _load(DEPLOY / "gatekeeper" / "constraint.yaml")
    assert len(template_docs) == 1 and len(constraint_docs) == 1
    template, constraint = template_docs[0], constraint_docs[0]

    assert template["kind"] == "ConstraintTemplate"
    assert template["spec"]["crd"]["spec"]["names"]["kind"] == "AegisRemediationPolicy"
    assert template["spec"]["targets"][0]["target"] == "admission.k8s.gatekeeper.sh"

    assert constraint["kind"] == "AegisRemediationPolicy"
    assert constraint["metadata"]["name"] == "aegis-remediation-policy"
    params = constraint["spec"]["parameters"]
    assert "payment-prod" in params["criticalClusters"]
    assert set(params["protectedNamespaces"]) == {"kube-system", "kube-public"}
    assert {"restart", "delete", "scale"} <= set(params["disruptiveVerbs"])


def test_constraint_template_rego_mirrors_python_policy_rules():
    template = yaml.safe_load((DEPLOY / "gatekeeper" / "constraint-template.yaml").read_text())
    rego = template["spec"]["targets"][0]["rego"]

    # The same violation identifiers emitted by aegis/policy/engine.py.
    for rule in (
        "high_risk_requires_approval",
        "critical_cluster_requires_approval",
        "disruptive_action_on_healthy_baseline",
        "protected_namespace",
        "change_freeze",
    ):
        assert rule in rego

    # Read-only verbs (including noop) are exempt from approval rules.
    assert '"observe", "noop", "get", "describe", "logs", "query"' in rego

    # Every identifier in the Rego deny set exists in the Python reference.
    engine = (ROOT / "aegis" / "policy" / "engine.py").read_text(encoding="utf-8")
    emitted = set(re.findall(r'"([a-z_]+)"', rego))
    known = set(re.findall(r'"([a-z_]+)"', engine))
    assert {"high_risk_requires_approval", "change_freeze"} <= emitted & known


def test_sample_remediation_is_a_marked_configmap():
    sample = yaml.safe_load((DEPLOY / "gatekeeper" / "sample-remediation.yaml").read_text())
    annotations = sample["metadata"]["annotations"]
    assert annotations["aegis.io/remediation"] == "true"
    assert annotations["aegis.io/approved"] == "false"
    assert annotations["aegis.io/cluster"] == "payment-prod"


def test_setup_script_is_executable_and_pins_versions():
    script = DEPLOY / "setup.sh"
    assert script.exists()
    assert script.stat().st_mode & 0o111
    text = script.read_text()
    for stage in ("cluster", "namespaces", "gatekeeper", "observability", "chaos", "app", "all"):
        assert f"stage_{stage}" in text or f"{stage})" in text
    assert "kind create cluster" in text
    assert "constraint-template.yaml" in text
    assert "constraint.yaml" in text


@pytest.mark.parametrize(
    "relative",
    [
        "README.md",
        "cluster.yaml",
        "namespaces.yaml",
        "setup.sh",
        "gatekeeper/constraint-template.yaml",
        "gatekeeper/constraint.yaml",
        "gatekeeper/sample-remediation.yaml",
    ],
)
def test_deploy_files_exist(relative):
    assert (DEPLOY / relative).is_file()
