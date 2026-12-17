"""
Calibration store and drift detection for risk control.

Calibration pairs ``(score, unsafe, cluster)`` are kept as JSONL so a deployed
threshold can be audited and re-fitted. Drift detection compares a recent
window of scores with a reference window using the two-sample
Kolmogorov-Smirnov statistic; when the score distribution moves, the threshold
should be re-calibrated (or adaptive inference enabled).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from aegis.risk.risk_control import (
    ConformalRiskController,
    RiskCalibrationResult,
    RiskController,
    budget_for_cluster,
)


@dataclass(frozen=True)
class CalibrationObservation:
    cluster: str
    score: float
    unsafe: bool


@dataclass(frozen=True)
class DriftReport:
    statistic: float
    drifted: bool
    threshold: float
    n_reference: int
    n_recent: int


def ks_statistic(reference: Iterable[float], recent: Iterable[float]) -> float:
    """Two-sample Kolmogorov-Smirnov statistic (max CDF gap)."""
    a = sorted(float(x) for x in reference)
    b = sorted(float(x) for x in recent)
    if not a or not b:
        return 0.0
    i = j = 0
    max_gap = 0.0
    while i < len(a) and j < len(b):
        if a[i] <= b[j]:
            value = a[i]
        else:
            value = b[j]
        while i < len(a) and a[i] <= value:
            i += 1
        while j < len(b) and b[j] <= value:
            j += 1
        gap = abs(i / len(a) - j / len(b))
        if gap > max_gap:
            max_gap = gap
    return float(max_gap)


class CalibrationStore:
    """Append-only store of calibration observations with optional persistence."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else None
        self._observations: list[CalibrationObservation] = []
        if self.path is not None and self.path.exists():
            self._load()

    def _load(self) -> None:
        assert self.path is not None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            self._observations.append(
                CalibrationObservation(
                    cluster=str(row["cluster"]),
                    score=float(row["score"]),
                    unsafe=bool(row["unsafe"]),
                )
            )

    def add(self, cluster: str, score: float, unsafe: bool) -> None:
        observation = CalibrationObservation(
            cluster=str(cluster), score=float(score), unsafe=bool(unsafe)
        )
        self._observations.append(observation)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "cluster": observation.cluster,
                            "score": observation.score,
                            "unsafe": observation.unsafe,
                        }
                    )
                    + "\n"
                )

    def extend(self, observations: Iterable[CalibrationObservation]) -> None:
        for item in observations:
            self.add(item.cluster, item.score, item.unsafe)

    def observations(self, cluster: str | None = None) -> list[CalibrationObservation]:
        if cluster is None:
            return list(self._observations)
        return [obs for obs in self._observations if obs.cluster == cluster]

    def scores(self, cluster: str | None = None) -> list[float]:
        return [obs.score for obs in self.observations(cluster)]

    def fit_controller(
        self,
        cluster: str,
        *,
        epsilon: float | None = None,
        gamma: float = 0.0,
    ) -> tuple[ConformalRiskController, RiskCalibrationResult]:
        rows = self.observations(cluster)
        if not rows:
            raise ValueError(f"no calibration observations for cluster {cluster!r}")
        budget = epsilon if epsilon is not None else budget_for_cluster(cluster)
        controller = ConformalRiskController(epsilon=budget, gamma=gamma)
        result = controller.calibrate(
            [row.score for row in rows], [row.unsafe for row in rows]
        )
        return controller, result

    def build_controller(self, gamma: float = 0.0) -> RiskController:
        """Fit one controller per cluster present in the store."""
        controller = RiskController(gamma=gamma)
        clusters = sorted({obs.cluster for obs in self._observations})
        for cluster in clusters:
            fitted, _ = self.fit_controller(cluster, gamma=gamma)
            controller.register_controller(cluster, fitted)
        return controller

    def detect_drift(
        self,
        cluster: str,
        recent: Iterable[float],
        *,
        reference_window: int = 100,
        threshold: float = 0.20,
    ) -> DriftReport:
        """
        Compare a recent score window with the last ``reference_window``
        calibration scores for this cluster.
        """
        reference = self.scores(cluster)[-reference_window:]
        recent_list = [float(x) for x in recent]
        statistic = ks_statistic(reference, recent_list)
        return DriftReport(
            statistic=statistic,
            drifted=statistic > threshold,
            threshold=threshold,
            n_reference=len(reference),
            n_recent=len(recent_list),
        )
