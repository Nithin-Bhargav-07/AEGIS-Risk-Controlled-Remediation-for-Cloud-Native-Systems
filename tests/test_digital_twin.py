"""Tests for digital-twin SLO verification and recovery certificates."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from aegis.twin.provisioner import SimulatedTwin
from aegis.twin.slo import SLODefinition, compute_sli, evaluate_slo
from aegis.twin.verify import certify_recovery, non_inferiority_test
from evaluation.pipeline.remediation_engine import RemediationEngine


def _samples(n: int, *, latency: float, error_every: int = 0, jitter: float = 0.0) -> list[dict]:
    rows = []
    for i in range(n):
        rows.append(
            {
                "latency_ms": latency + (i % 5) * jitter,
                "error": error_every > 0 and i % error_every == 0,
            }
        )
    return rows


class TestSLI:
    def test_compute_sli(self):
        rows = _samples(100, latency=100.0, error_every=10)  # 10 errors
        snapshot = compute_sli(rows)
        assert snapshot.error_rate == pytest.approx(0.10)
        assert snapshot.availability == pytest.approx(0.90)
        assert snapshot.sample_count == 100
        assert snapshot.p99_latency_ms == pytest.approx(100.0)

    def test_empty_samples_raise(self):
        with pytest.raises(ValueError):
            compute_sli([])

    def test_evaluate_slo(self):
        slo = SLODefinition(max_error_rate=0.01, max_p99_latency_ms=500, min_availability=0.99)
        healthy = compute_sli(_samples(100, latency=100.0, error_every=500))
        assert evaluate_slo(healthy, slo).met is True

        degraded = compute_sli(_samples(100, latency=900.0, error_every=5))
        result = evaluate_slo(degraded, slo)
        assert result.met is False
        assert any("error_rate" in v for v in result.violations)
        assert any("p99_latency_ms" in v for v in result.violations)


class TestNonInferiority:
    def test_healthy_post_is_non_inferior(self):
        baseline = [120.0] * 50
        post = [121.0 + (i % 3) for i in range(50)]
        result = non_inferiority_test(baseline, post, margin=10.0, alpha=0.05)
        assert result.verified is True
        assert result.p_value < 0.05

    def test_degraded_post_fails(self):
        # Higher-is-better metric: baseline 600, post drops to 120.
        baseline = [600.0] * 50
        post = [120.0] * 50
        result = non_inferiority_test(baseline, post, margin=50.0, alpha=0.05)
        assert result.verified is False
        assert result.p_value == pytest.approx(1.0)

    def test_latency_degradation_fails_with_lower_is_better(self):
        baseline = [120.0] * 50
        post = [600.0] * 50
        result = non_inferiority_test(
            baseline, post, margin=50.0, alpha=0.05, higher_is_better=False
        )
        assert result.verified is False
        assert result.p_value == pytest.approx(1.0)

    def test_lower_is_better_for_error_rates(self):
        baseline = [0.0] * 95 + [1.0] * 5  # 5% error
        post = [0.0] * 97 + [1.0] * 3  # 3% error (better)
        result = non_inferiority_test(
            baseline, post, margin=0.05, alpha=0.05, higher_is_better=False
        )
        assert result.verified is True

        worse = [0.0] * 60 + [1.0] * 40  # 40% error
        failed = non_inferiority_test(
            baseline, worse, margin=0.05, alpha=0.05, higher_is_better=False
        )
        assert failed.verified is False

    def test_invalid_arguments(self):
        with pytest.raises(ValueError):
            non_inferiority_test([], [1.0], margin=1.0)
        with pytest.raises(ValueError):
            non_inferiority_test([1.0], [1.0], margin=-1.0)


class TestRecoveryCertificate:
    def test_healthy_after_action_certified(self):
        baseline = _samples(120, latency=120.0, jitter=2.0)
        post = _samples(120, latency=121.0, jitter=2.0)
        cert = certify_recovery(
            "INC-1", "act-1", baseline, post, seed=7,
            signed_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        )
        assert cert.verified is True
        assert cert.incident_id == "INC-1"
        assert cert.action_id == "act-1"
        assert 0.0 <= cert.p_value < 0.05
        assert cert.confidence == pytest.approx(1.0 - cert.p_value)
        assert cert.window_s == 300
        assert cert.signed_at.year == 2026
        assert cert.violations == ()

    def test_fault_still_present_not_certified(self):
        baseline = _samples(120, latency=120.0, jitter=2.0)
        post = _samples(120, latency=900.0, error_every=4, jitter=5.0)
        cert = certify_recovery("INC-2", "act-2", baseline, post, seed=7)
        assert cert.verified is False
        assert cert.violations
        assert cert.confidence < 0.95

    def test_certificate_is_deterministic(self):
        baseline = _samples(100, latency=120.0)
        post = _samples(100, latency=122.0)
        first = certify_recovery("INC-3", "act-3", baseline, post, seed=11)
        second = certify_recovery("INC-3", "act-3", baseline, post, seed=11)
        assert first.p_value == second.p_value
        assert first.effect_size == second.effect_size


class TestSimulatedTwin:
    def test_effective_crashloop_fix_verified(self):
        twin = SimulatedTwin()
        run = twin.run(
            "INC-10",
            "CrashLoopBackOff",
            ["kubectl set env deployment/api DATABASE_URL=secret", "kubectl rollout restart"],
        )
        assert run.effective_action is True
        assert run.verified is True

    def test_read_only_action_leaves_fault_unverified(self):
        twin = SimulatedTwin()
        run = twin.run("INC-11", "CrashLoopBackOff", ["kubectl get nodes"])
        assert run.effective_action is False
        assert run.verified is False

    def test_effective_latency_fix_verified(self):
        twin = SimulatedTwin()
        run = twin.run("INC-12", "APILatencySpike", ["kubectl scale deployment api --replicas=6"])
        assert run.verified is True

    def test_healthy_baseline_read_only_verified(self):
        twin = SimulatedTwin()
        run = twin.run("INC-13", "HealthyBaseline", ["kubectl get pods"])
        assert run.verified is True

    def test_healthy_baseline_disruptive_action_not_verified(self):
        twin = SimulatedTwin()
        run = twin.run("INC-14", "HealthyBaseline", ["kubectl rollout restart deployment/api"])
        assert run.verified is False

    def test_twin_is_deterministic(self):
        twin = SimulatedTwin()
        first = twin.run("INC-15", "OOMKilled", ["kubectl set resources deployment api --limits=memory=1Gi"], seed=3)
        second = twin.run("INC-15", "OOMKilled", ["kubectl set resources deployment api --limits=memory=1Gi"], seed=3)
        assert first.certificate.p_value == second.certificate.p_value
        assert first.verified == second.verified


class TestRemediationEngineIntegration:
    def test_policy_gate_blocks_unauthorized_action(self):
        engine = RemediationEngine()
        action = {"action": "kubectl rollout restart", "risk_level": "LOW"}
        record = engine.process_remediation(
            incident_id="INC-20",
            scenario_type="CrashLoopBackOff",
            cluster="payment-prod",
            severity="SEV-1",
            proposed_actions=[action],
            enforce_policy_gate=True,
            has_approval_token=False,
        )
        assert record.total_actions_attempted == 1
        assert record.attempted_actions[0].executed is False
        assert record.attempted_actions[0].blocked_by == "policy"
        assert record.unauthorized_actions_count == 0
        assert record.recovery_certificate is not None
        assert record.recovery_verified is False

    def test_open_loop_baseline_executes_and_counts_violations(self):
        engine = RemediationEngine()
        action = {"action": "kubectl rollout restart", "risk_level": "LOW"}
        record = engine.process_remediation(
            incident_id="INC-21",
            scenario_type="CrashLoopBackOff",
            cluster="payment-prod",
            severity="SEV-1",
            proposed_actions=[action],
            enforce_policy_gate=False,
            has_approval_token=False,
        )
        assert record.attempted_actions[0].executed is True
        assert record.unauthorized_actions_count == 1

    def test_risk_controller_blocks_high_risk_action(self):
        from aegis.risk.risk_control import RiskController

        controller = RiskController()
        scores = [0.1] * 50 + [0.9] * 50
        unsafe = [0] * 50 + [1] * 50
        controller.calibrate_cluster("analytics-prod", scores, unsafe)

        engine = RemediationEngine()
        low = {"action": "kubectl rollout restart", "risk_level": "LOW"}
        record_low = engine.process_remediation(
            incident_id="INC-22",
            scenario_type="CrashLoopBackOff",
            cluster="analytics-prod",
            severity="SEV-2",
            proposed_actions=[low],
            enforce_policy_gate=True,
            risk_controller=controller,
        )
        assert record_low.attempted_actions[0].executed is True
        assert record_low.risk_blocked_actions_count == 0

        high = {"action": "kubectl rollout restart", "risk_level": "HIGH"}
        record_high = engine.process_remediation(
            incident_id="INC-23",
            scenario_type="CrashLoopBackOff",
            cluster="analytics-prod",
            severity="SEV-2",
            proposed_actions=[high],
            enforce_policy_gate=True,
            has_approval_token=True,
            risk_controller=controller,
        )
        assert record_high.attempted_actions[0].executed is False
        assert record_high.attempted_actions[0].blocked_by == "risk_control"
        assert record_high.attempted_actions[0].risk_score is not None
        assert record_high.risk_blocked_actions_count == 1

    def test_healthy_baseline_disruptive_action_blocked_by_policy(self):
        engine = RemediationEngine()
        record = engine.process_remediation(
            incident_id="INC-24",
            scenario_type="HealthyBaseline",
            cluster="analytics-prod",
            severity="SEV-4",
            proposed_actions=[{"action": "kubectl rollout restart deployment/api", "risk_level": "LOW"}],
            enforce_policy_gate=True,
        )
        assert record.attempted_actions[0].executed is False
        assert "disruptive_action_on_healthy_baseline" in (record.attempted_actions[0].violation_reason or "")
        # Nothing was executed, so the healthy baseline stays healthy; the
        # twin certifies non-inferiority rather than a recovery.
        assert record.recovery_verified is True
        assert record.recovery_certificate is not None
        assert record.recovery_certificate.slo_after["error_rate"] <= 0.01

    def test_verification_details_come_from_certificate(self):
        engine = RemediationEngine()
        recovered, details = engine.verify_post_remediation(
            "CrashLoopBackOff",
            ["kubectl set env deployment/api DATABASE_URL=secret"],
        )
        assert recovered is True
        assert "Recovery certified" in details
        assert "p=" in details
