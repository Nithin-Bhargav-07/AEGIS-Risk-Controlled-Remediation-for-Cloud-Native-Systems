"""
Split-Conformal Prediction Engine for Kubernetes Incident Classification.

Provides finite-sample valid prediction sets C(x) with guaranteed marginal coverage
P(Y in C(X)) >= 1 - alpha on unseen test incidents.

Calibration and testing MUST use strictly separate data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any
import numpy as np


@dataclass
class ConformalCalibrationResult:
    alpha: float
    target_coverage: float
    calibration_size: int
    quantile_threshold: float
    nonconformity_scores: list[float] = field(default_factory=list)


class ConformalPredictor:
    """
    Split-Conformal Predictor for multi-class incident condition classification.
    """

    def __init__(self, alpha: float = 0.10):
        """
        Args:
            alpha: Significance level (default: 0.10 for nominal 90% coverage).
        """
        self.alpha = alpha
        self.calibration_result: ConformalCalibrationResult | None = None

    def calibrate(self, probs_matrix: np.ndarray, true_labels: list[int]) -> ConformalCalibrationResult:
        """
        Calibrate non-conformity threshold on separate calibration split.

        Args:
            probs_matrix: (N_cal, C) predicted class probability distributions.
            true_labels: (N_cal,) true integer class labels in 0..C-1.

        Returns:
            ConformalCalibrationResult with empirical quantile threshold.
        """
        n = len(true_labels)
        if n == 0:
            raise ValueError("Calibration set cannot be empty")

        # Non-conformity score: s_i = 1 - P(y_i | x_i)
        scores = []
        for i in range(n):
            y = true_labels[i]
            p_y = float(probs_matrix[i, y])
            s_i = 1.0 - p_y
            scores.append(s_i)

        scores_arr = np.array(scores)

        # Standard finite-sample adjusted quantile: ceil((n + 1) * (1 - alpha)) / n
        level = min(1.0, math.ceil((n + 1) * (1 - self.alpha)) / n)
        # Using nearest/higher quantile for conservative coverage guarantee
        q_val = float(np.quantile(scores_arr, level, method="higher"))

        self.calibration_result = ConformalCalibrationResult(
            alpha=self.alpha,
            target_coverage=1.0 - self.alpha,
            calibration_size=n,
            quantile_threshold=q_val,
            nonconformity_scores=scores,
        )
        return self.calibration_result

    def predict_set(self, prob_dist: np.ndarray, class_names: list[str]) -> list[str]:
        """
        Construct prediction set C(x) for a single test incident.

        Args:
            prob_dist: (C,) probability distribution over classes.
            class_names: List of class name strings corresponding to indices 0..C-1.

        Returns:
            List of class names included in prediction set C(x).
        """
        if self.calibration_result is None:
            raise RuntimeError("ConformalPredictor must be calibrated before prediction")

        q_val = self.calibration_result.quantile_threshold
        pred_set = []

        for idx, class_name in enumerate(class_names):
            p = float(prob_dist[idx])
            # Non-conformity for candidate class: 1 - p
            if (1.0 - p) <= q_val:
                pred_set.append(class_name)

        # If set is empty due to extreme non-conformity, include argmax to guarantee non-empty set
        if not pred_set:
            best_idx = int(np.argmax(prob_dist))
            pred_set.append(class_names[best_idx])

        return pred_set

    @staticmethod
    def evaluate_test_coverage(
        prediction_sets: list[list[str]],
        true_class_names: list[str],
    ) -> tuple[float, float]:
        """
        Compute empirical coverage and average prediction set size on test data.

        Returns:
            (coverage, avg_set_size)
        """
        n = len(true_class_names)
        if n == 0:
            return 0.0, 0.0

        hits = 0
        total_size = 0

        for pred_set, true_name in zip(prediction_sets, true_class_names):
            if true_name in pred_set:
                hits += 1
            total_size += len(pred_set)

        coverage = hits / n
        avg_set_size = total_size / n
        return coverage, avg_set_size
