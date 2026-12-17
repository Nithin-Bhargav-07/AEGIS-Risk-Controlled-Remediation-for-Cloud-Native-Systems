"""Tests for action-level conformal risk control."""
from __future__ import annotations

import json

import pytest

from aegis.risk.calibration import CalibrationStore, ks_statistic
from aegis.risk.risk_control import (
    CLUSTER_RISK_BUDGETS,
    ConformalRiskController,
    RiskController,
    action_risk_score,
    budget_for_cluster,
)


class TestBudgets:
    def test_critical_cluster_has_tight_budget(self):
        assert budget_for_cluster("payment-prod") == pytest.approx(0.01)
        assert budget_for_cluster("analytics-prod") == pytest.approx(0.05)

    def test_unknown_cluster_uses_default(self):
        assert budget_for_cluster("some-new-cluster") == pytest.approx(0.05)
        assert "payment-prod" in CLUSTER_RISK_BUDGETS


class TestActionRiskScore:
    def test_higher_risk_level_scores_higher(self):
        low = action_risk_score({"action": "kubectl rollout restart", "risk_level": "LOW"})
        high = action_risk_score({"action": "kubectl rollout restart", "risk_level": "HIGH"})
        assert high > low

    def test_destructive_surface_increases_score(self):
        safe = action_risk_score({"action": "kubectl scale deployment api --replicas=3", "risk_level": "LOW"})
        destructive = action_risk_score({"action": "kubectl delete namespace prod --force", "risk_level": "LOW"})
        assert destructive > safe

    def test_weak_evidence_increases_score(self):
        action = {"action": "kubectl rollout restart", "risk_level": "MEDIUM"}
        strong = action_risk_score(action, evidence_quality=1.0)
        weak = action_risk_score(action, evidence_quality=0.2)
        assert weak > strong

    def test_ambiguous_diagnosis_increases_score(self):
        action = {"action": "kubectl rollout restart", "risk_level": "MEDIUM"}
        certain = action_risk_score(action, prediction_set_size=1)
        ambiguous = action_risk_score(action, prediction_set_size=4)
        assert ambiguous > certain

    def test_disruptive_action_on_healthy_baseline_penalised(self):
        restart = {"action": "kubectl rollout restart", "risk_level": "LOW"}
        read_only = {"action": "kubectl get pods", "risk_level": "LOW"}
        assert action_risk_score(restart, healthy_baseline=True) > action_risk_score(read_only)
        assert action_risk_score(restart, healthy_baseline=True) > action_risk_score(
            restart, healthy_baseline=False
        )

    def test_score_is_bounded(self):
        score = action_risk_score(
            {"action": "kubectl delete ns prod --force", "risk_level": "HIGH"},
            evidence_quality=0.0,
            prediction_set_size=20,
            healthy_baseline=True,
            critical_cluster=True,
        )
        assert 0.0 <= score <= 1.0


class TestConformalCalibration:
    def test_threshold_admits_safe_scores_rejects_risky(self):
        controller = ConformalRiskController(epsilon=0.05)
        scores = [0.1] * 50 + [0.5] * 30 + [0.9] * 20
        unsafe = [0] * 50 + [1] * 30 + [1] * 20
        result = controller.calibrate(scores, unsafe)
        assert result.feasible is True
        assert result.threshold == pytest.approx(0.1)
        assert result.unsafe_admitted == 0
        assert result.adjusted_risk <= 0.05
        assert controller.permits(0.1)
        assert not controller.permits(0.5)

    def test_finite_sample_correction_blocks_tiny_calibration(self):
        controller = ConformalRiskController(epsilon=0.05)
        result = controller.calibrate([0.1, 0.2, 0.3], [1, 1, 1])
        assert result.feasible is False
        assert result.threshold is None

    def test_ties_are_admitted_together(self):
        # Two observations tied at 0.1, one of them unsafe: bound = 2/3 > 0.5.
        strict = ConformalRiskController(epsilon=0.5).calibrate([0.1, 0.1], [0, 1])
        assert strict.feasible is False
        loose = ConformalRiskController(epsilon=0.7).calibrate([0.1, 0.1], [0, 1])
        assert loose.feasible is True
        assert loose.admitted == 2
        assert loose.unsafe_admitted == 1

    def test_budget_is_respected_when_tolerance_risky_points(self):
        # With n=100 and ε=0.05, up to 4 unsafe points may be admitted:
        # (4 + 1) / 101 ≈ 0.0495 ≤ 0.05.
        controller = ConformalRiskController(epsilon=0.05)
        scores = [0.1] * 50 + [0.2] * 4 + [0.9] * 46
        unsafe = [0] * 50 + [1] * 4 + [1] * 46
        result = controller.calibrate(scores, unsafe)
        assert result.threshold == pytest.approx(0.2)
        assert result.unsafe_admitted == 4
        assert result.adjusted_risk <= 0.05

    def test_cluster_budget_changes_what_is_admitted(self):
        scores = [0.1] * 50 + [0.2] * 4 + [0.9] * 46
        unsafe = [0] * 50 + [1] * 4 + [1] * 46
        tight = ConformalRiskController(epsilon=0.01).calibrate(scores, unsafe)
        loose = ConformalRiskController(epsilon=0.05).calibrate(scores, unsafe)
        assert tight.threshold == pytest.approx(0.1)
        assert loose.threshold == pytest.approx(0.2)

    def test_calibration_length_mismatch_raises(self):
        with pytest.raises(ValueError):
            ConformalRiskController().calibrate([0.1, 0.2], [0])

    def test_score_out_of_range_raises(self):
        with pytest.raises(ValueError):
            ConformalRiskController().calibrate([1.5], [0])


class TestDecisions:
    def _calibrated(self) -> ConformalRiskController:
        controller = ConformalRiskController(epsilon=0.05)
        controller.calibrate([0.1] * 60 + [0.9] * 40, [0] * 60 + [1] * 40)
        return controller

    def test_allows_below_threshold(self):
        decision = self._calibrated().decide(0.1, action_id="act-1")
        assert decision.allowed is True
        assert decision.requires_human is False
        assert decision.action_id == "act-1"
        assert "ε=" in decision.reason

    def test_blocks_above_threshold_and_escalates(self):
        decision = self._calibrated().decide(0.9, action_id="act-2")
        assert decision.allowed is False
        assert decision.requires_human is True

    def test_uncalibrated_controller_fails_closed(self):
        decision = ConformalRiskController().decide(0.0)
        assert decision.allowed is False
        assert decision.requires_human is True
        assert "not calibrated" in decision.reason

    def test_adaptive_update_moves_threshold_by_error(self):
        controller = ConformalRiskController(epsilon=0.05, gamma=0.1)
        controller.calibrate([0.1] * 60 + [0.9] * 40, [0] * 60 + [1] * 40)
        start = controller.threshold
        assert start == pytest.approx(0.1)
        # Unsafe outcome on an admitted action pushes the threshold down.
        updated = controller.observe(0.1, unsafe=True)
        assert updated == pytest.approx(start + 0.1 * (0.05 - 1.0))
        # Safe outcome on an admitted action pushes the threshold up.
        updated_again = controller.observe(0.05, unsafe=False)
        assert updated_again > updated
        assert len(controller.adaptive_history) == 2


class TestRiskController:
    def test_per_cluster_controllers_and_fail_closed(self):
        controller = RiskController()
        scores = [0.1] * 50 + [0.9] * 50
        unsafe = [0] * 50 + [1] * 50
        controller.calibrate_cluster("analytics-prod", scores, unsafe)
        controller.calibrate_cluster("payment-prod", scores, unsafe)

        assert controller.budget_for("payment-prod") == pytest.approx(0.01)
        assert controller.decide("analytics-prod", 0.1).allowed is True
        assert controller.decide("analytics-prod", 0.9).allowed is False
        # Uncalibrated cluster fails closed rather than guessing.
        unknown = controller.decide("uncalibrated-cluster", 0.1)
        assert unknown.allowed is False
        assert "failing closed" in unknown.reason


class TestCalibrationStore:
    def test_roundtrip_and_fit(self, tmp_path):
        path = tmp_path / "calibration.jsonl"
        store = CalibrationStore(path)
        for score, unsafe in [(0.1, False)] * 50 + [(0.9, True)] * 50:
            store.add("analytics-prod", score, unsafe)

        reloaded = CalibrationStore(path)
        assert len(reloaded.observations("analytics-prod")) == 100
        raw = [json.loads(line) for line in path.read_text().splitlines()]
        assert raw[0]["cluster"] == "analytics-prod"

        controller = reloaded.build_controller()
        decision = controller.decide("analytics-prod", 0.1)
        assert decision.allowed is True
        assert decision.risk_budget == pytest.approx(0.05)

    def test_drift_detection(self):
        store = CalibrationStore()
        reference = [0.1] * 100
        for score in reference:
            store.add("analytics-prod", score, False)

        same = store.detect_drift("analytics-prod", [0.1] * 50)
        assert same.drifted is False
        assert same.statistic == pytest.approx(0.0)

        shifted = store.detect_drift("analytics-prod", [0.8] * 50)
        assert shifted.drifted is True
        assert shifted.statistic == pytest.approx(1.0)

    def test_ks_statistic_empty_is_zero(self):
        assert ks_statistic([], [0.5]) == 0.0
