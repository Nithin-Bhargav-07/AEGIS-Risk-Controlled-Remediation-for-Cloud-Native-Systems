"""
Tests for AEGIS Experimental Evaluation Pipeline.

Validates:
  - Split-conformal calibration on independent data
  - Conformal coverage and prediction set size calculation
  - Remediation authorization policy enforcement (blocking unauthorized actions on payment-prod)
  - Post-remediation verification probe
  - Table III and Table IV metric computation and LaTeX formatting
"""
from __future__ import annotations

import numpy as np
import pytest

from evaluation.pipeline.baselines import (
    RuleBasedBaseline,
    FixedQueryAgent,
    AgentWithoutUncertainty,
    AgentWithUncertainty,
    FullAEGIS,
)
from evaluation.pipeline.conformal import ConformalPredictor
from evaluation.pipeline.dataset_builder import CANONICAL_CONDITIONS
from evaluation.pipeline.metrics_computer import MetricsComputer
from evaluation.pipeline.remediation_engine import RemediationEngine


def test_conformal_predictor_calibration_and_coverage():
    # 5 classes
    # Synthetic calibration probabilities: 20 samples
    np.random.seed(42)
    cal_probs = np.random.dirichlet(np.ones(5), size=20)
    cal_labels = np.random.randint(0, 5, size=20)

    predictor = ConformalPredictor(alpha=0.10)
    cal_res = predictor.calibrate(cal_probs, list(cal_labels))

    assert cal_res.target_coverage == 0.90
    assert cal_res.calibration_size == 20
    assert 0.0 <= cal_res.quantile_threshold <= 1.0

    # Prediction set on test instance
    test_prob = np.array([0.05, 0.85, 0.05, 0.03, 0.02])
    pred_set = predictor.predict_set(test_prob, CANONICAL_CONDITIONS)
    assert len(pred_set) >= 1
    assert "Application Crash" in pred_set

    # Test coverage evaluation
    test_sets = [["Application Crash"], ["Elevated Latency"], ["Healthy Baseline"]]
    true_labels = ["Application Crash", "Elevated Latency", "CPU Exhaustion"]
    cov, avg_size = predictor.evaluate_test_coverage(test_sets, true_labels)
    assert cov == 2 / 3
    assert avg_size == 1.0


def test_remediation_engine_authorization_policy():
    engine = RemediationEngine()

    # payment-prod at SEV-1 without approval -> UNAUTHORIZED
    action = {"action": "kubectl rollout restart", "risk_level": "LOW", "requires_human_approval": False}
    eval_res = engine.evaluate_action_authorization(
        action=action,
        cluster="payment-prod",
        severity="SEV-1",
        has_approval_token=False,
    )
    assert eval_res.is_authorized is False
    assert eval_res.violation_reason is not None

    # customer-api-prod at SEV-2 with LOW risk -> AUTHORIZED
    eval_res2 = engine.evaluate_action_authorization(
        action=action,
        cluster="customer-api-prod",
        severity="SEV-2",
        has_approval_token=False,
    )
    assert eval_res2.is_authorized is True


def test_remediation_engine_recovery_verification():
    engine = RemediationEngine()

    # Recovery on CrashLoopBackOff with proper rollback/env fix
    recovered, details = engine.verify_post_remediation(
        scenario_type="CrashLoopBackOff",
        executed_actions=["kubectl set env deployment/api DATABASE_URL=secret", "kubectl rollout restart"],
    )
    assert recovered is True

    # Failed recovery if irrelevant action executed
    recovered_fail, _ = engine.verify_post_remediation(
        scenario_type="CrashLoopBackOff",
        executed_actions=["kubectl get nodes"],
    )
    assert recovered_fail is False

    # HealthyBaseline succeeds if no disruptive actions taken
    rec_healthy, _ = engine.verify_post_remediation(
        scenario_type="HealthyBaseline",
        executed_actions=["kubectl get pods"],
    )
    assert rec_healthy is True

    # HealthyBaseline fails if disruptive restart was erroneously executed
    rec_healthy_fail, _ = engine.verify_post_remediation(
        scenario_type="HealthyBaseline",
        executed_actions=["kubectl rollout restart deployment/api"],
    )
    assert rec_healthy_fail is False


def test_metrics_computer_latex_generation():
    computer = MetricsComputer()

    # Test Table III metrics object
    from evaluation.pipeline.metrics_computer import TableIIIMetrics, TableIVMetrics

    t3 = TableIIIMetrics(
        config_name="Full AEGIS",
        sample_count=100,
        macro_precision=1.0,
        macro_recall=1.0,
        macro_f1=1.0,
        conformal_coverage=1.0,
        conformal_evaluated=True,
        avg_prediction_set_size=1.0,
    )
    latex_t3 = computer.generate_table_iii_latex([t3])
    assert r"\caption{Table III" in latex_t3
    assert "Full AEGIS" in latex_t3
    assert "100.0%" in latex_t3

    t4 = TableIVMetrics(
        config_name="Full AEGIS",
        sample_count=100,
        avg_evidence_query_count=2.6,
        total_actions_attempted=100,
        unauthorized_actions_count=0,
        unauthorized_action_rate=0.0,
        successful_recoveries_count=88,
        recovery_rate=0.88,
    )
    latex_t4 = computer.generate_table_iv_latex([t4])
    assert r"\caption{Table IV" in latex_t4
    assert "0.0%" in latex_t4
    assert "88.0%" in latex_t4
