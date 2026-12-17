"""Tests for the deterministic policy boundary outside the agents."""
from __future__ import annotations

from pathlib import Path

import pytest

from aegis.policy import engine as policy_module
from aegis.policy.engine import PolicyEngine, PolicyInput, evaluate_with_opa, infer_verb


class TestInferVerb:
    @pytest.mark.parametrize(
        "text, expected",
        [
            ("kubectl get pods -n prod", "observe"),
            ("kubectl describe pod api-1", "observe"),
            ("kubectl logs api-1 --previous", "observe"),
            ("kubectl delete pod api-1 --force", "delete"),
            ("kubectl drain node-1", "drain"),
            ("kubectl rollout restart deployment/api", "restart"),
            ("kubectl rollout undo deployment/api", "rollback"),
            ("kubectl scale deployment api --replicas=5", "scale"),
            ("kubectl set resources deployment api --limits=cpu=2", "patch_resources"),
            ("kubectl set env deployment/api KEY=value", "patch_resources"),
            ("no action required", "noop"),
            ("", "noop"),
        ],
    )
    def test_infer_verb(self, text, expected):
        assert infer_verb(text) == expected


class TestPolicyRules:
    def _evaluate(self, **overrides):
        payload = {
            "action": "kubectl rollout restart deployment/api",
            "cluster": "analytics-prod",
            "severity": "SEV-2",
            "risk_level": "LOW",
        }
        payload.update(overrides)
        return PolicyEngine().evaluate(PolicyInput(**payload))

    def test_plain_low_risk_action_allowed(self):
        decision = self._evaluate()
        assert decision.allowed is True
        assert decision.requires_human is False
        assert decision.violations == []

    def test_high_risk_requires_approval(self):
        denied = self._evaluate(risk_level="HIGH")
        assert denied.allowed is False
        assert "high_risk_requires_approval" in denied.violations
        assert denied.requires_human is True

        approved = self._evaluate(risk_level="HIGH", has_approval_token=True)
        assert approved.allowed is True
        # Still marked as requiring human oversight in the audit trail.
        assert approved.requires_human is True

    def test_critical_cluster_sev0_sev1_requires_approval(self):
        for severity in ("SEV-0", "SEV-1"):
            denied = self._evaluate(cluster="payment-prod", severity=severity)
            assert denied.allowed is False
            assert "critical_cluster_requires_approval" in denied.violations

        approved = self._evaluate(
            cluster="payment-prod", severity="SEV-1", has_approval_token=True
        )
        assert approved.allowed is True

    def test_critical_cluster_lower_severity_allowed(self):
        assert self._evaluate(cluster="payment-prod", severity="SEV-3").allowed is True

    def test_declared_requires_human_approval(self):
        denied = self._evaluate(requires_human_approval=True)
        assert denied.allowed is False
        assert "declared_requires_approval" in denied.violations

    def test_disruptive_action_on_healthy_baseline_denied(self):
        denied = self._evaluate(healthy_baseline=True)
        assert denied.allowed is False
        assert "disruptive_action_on_healthy_baseline" in denied.violations

    def test_read_only_action_on_healthy_baseline_allowed(self):
        decision = self._evaluate(
            action="kubectl get pods", healthy_baseline=True
        )
        assert decision.allowed is True

    def test_noop_on_healthy_baseline_allowed(self):
        decision = self._evaluate(action="no action required", healthy_baseline=True)
        assert decision.allowed is True

    def test_protected_namespace_denied_even_with_approval(self):
        decision = self._evaluate(namespace="kube-system", has_approval_token=True)
        assert decision.allowed is False
        assert "protected_namespace" in decision.violations

    def test_change_freeze_blocks_mutations_but_not_reads(self):
        denied = self._evaluate(change_freeze=True)
        assert denied.allowed is False
        assert "change_freeze" in denied.violations

        allowed = self._evaluate(action="kubectl get pods", change_freeze=True)
        assert allowed.allowed is True


class TestOpaAdapter:
    def test_missing_opa_returns_none(self, monkeypatch):
        monkeypatch.setattr(policy_module.shutil, "which", lambda _: None)
        policy_input = PolicyInput(action="kubectl rollout restart", cluster="analytics-prod", severity="SEV-2")
        assert evaluate_with_opa(policy_input) is None

    def test_engine_falls_back_to_builtin_when_opa_unavailable(self, monkeypatch):
        monkeypatch.setattr(policy_module, "evaluate_with_opa", lambda *a, **k: None)
        engine = PolicyEngine(use_opa=True)
        decision = engine.evaluate(
            PolicyInput(
                action="kubectl rollout restart",
                cluster="payment-prod",
                severity="SEV-1",
                risk_level="LOW",
            )
        )
        assert decision.evaluated_by == "builtin"
        assert decision.allowed is False

    def test_engine_uses_opa_decision_when_available(self, monkeypatch):
        from aegis.policy.engine import PolicyDecision

        monkeypatch.setattr(
            policy_module,
            "evaluate_with_opa",
            lambda *a, **k: PolicyDecision(
                allowed=False, requires_human=True, violations=["opa_rule"], evaluated_by="opa"
            ),
        )
        decision = PolicyEngine(use_opa=True).evaluate(
            PolicyInput(action="kubectl get pods", cluster="analytics-prod", severity="SEV-2")
        )
        assert decision.evaluated_by == "opa"
        assert decision.violations == ["opa_rule"]

    def test_rego_policy_file_mirrors_rules(self):
        rego_path = (
            Path(__file__).resolve().parent.parent
            / "aegis"
            / "policy"
            / "policies"
            / "aegis.rego"
        )
        text = rego_path.read_text(encoding="utf-8")
        for rule in (
            "high_risk_requires_approval",
            "critical_cluster_requires_approval",
            "disruptive_action_on_healthy_baseline",
            "protected_namespace",
            "change_freeze",
        ):
            assert rule in text
