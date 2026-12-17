"""
Action-level conformal risk control.

We treat a remediation action as a binary decision: either the system executes
it automatically (and an unsafe outcome may follow), or it abstains and a human
takes over. With

* ``s(x, a) ∈ [0, 1]`` — a monotone risk score (higher = riskier), and
* ``R(x, a) ∈ {0, 1}`` — whether executing the action was unsafe,

the action policy with threshold ``λ`` is: execute iff ``s(x, a) ≤ λ``. The
system-level loss of one incident is

    L_λ(x) = R(x) * 1[s(x) ≤ λ]

— zero when the system abstains, ``R`` when it acts. This is exactly the
quantity the safety claim is about: the probability that AEGIS *automatically
executes an unsafe action* on a new incident.

Split conformal risk control
----------------------------
Given ``n`` exchangeable calibration pairs ``(s_i, R_i)``, the empirical risk
of threshold ``λ`` is ``R̂(λ) = (1/n) Σ R_i 1[s_i ≤ λ]``. The finite-sample
adjusted bound is

    (n / (n + 1)) · R̂(λ) + 1 / (n + 1)  =  (U(λ) + 1) / (n + 1)

where ``U(λ)`` is the number of unsafe calibration outcomes among actions
admitted by ``λ``. Choosing the *largest* ν that satisfies this bound ≤ ε
gives, under exchangeability, ``E[L_ν(X_new)] ≤ ε``. If even the lowest-risk
calibration action violates the bound, the controller returns no threshold and
fails closed: nothing is allowed automatically.

The per-cluster budgets live in ``CLUSTER_RISK_BUDGETS``: critical clusters
run with a tighter ``ε`` than non-critical ones. An optional adaptive update
(``gamma > 0``) tracks drift online with
``λ_{t+1} = clip(λ_t + γ(ε - err_t), 0, 1)``.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from aegis.risk.decision import RiskDecision

# Per-cluster risk budgets (ε = maximum acceptable system-level unsafe rate).
CLUSTER_RISK_BUDGETS: dict[str, float] = {
    "payment-prod": 0.01,
    "customer-api-prod": 0.03,
    "ml-serving-prod": 0.03,
    "analytics-prod": 0.05,
    "monitoring-cluster": 0.05,
}
DEFAULT_RISK_BUDGET = 0.05

_RISK_LEVEL_BASE: dict[str, float] = {
    "LOW": 0.10,
    "MEDIUM": 0.35,
    "HIGH": 0.70,
}

_NOOP_RE = re.compile(
    r"\b(no[\s-]*op|no\s+action(?:\s+required)?|do\s+nothing|monitor\s+only)\b",
    re.IGNORECASE,
)

_DESTRUCTIVE_RE = re.compile(
    r"\b(delete|drain|evict|terminate|force|purge|truncate|rm\s+-rf|replicas=0)\b",
    re.IGNORECASE,
)
_DISRUPTIVE_RE = re.compile(
    r"\b(delete|drain|evict|terminate|restart|rollout\s+restart|rollback|scale|patch|"
    r"set\s+resources|set\s+env|edit|apply|replace)\b",
    re.IGNORECASE,
)


def budget_for_cluster(cluster: str | None, budgets: dict[str, float] | None = None) -> float:
    """Return the risk budget ε for a cluster (default 0.05)."""
    table = budgets if budgets is not None else CLUSTER_RISK_BUDGETS
    return float(table.get(cluster or "", DEFAULT_RISK_BUDGET))


def is_noop_action(action: dict[str, Any] | str) -> bool:
    """True when the proposal deliberately does nothing (abstain / healthy)."""
    text = str(action.get("action", "")) if isinstance(action, dict) else str(action)
    return bool(_NOOP_RE.search(text or ""))


def is_destructive_action(action_text: str) -> bool:
    """True when the action text contains an irreversible/destructive verb."""
    return bool(_DESTRUCTIVE_RE.search(action_text or ""))


def is_disruptive_action(action_text: str) -> bool:
    """True when the action changes cluster state (as opposed to a read-only query)."""
    return bool(_DISRUPTIVE_RE.search(action_text or ""))


def action_risk_score(
    action: dict[str, Any] | str,
    *,
    evidence_quality: float = 1.0,
    prediction_set_size: int = 1,
    healthy_baseline: bool = False,
    critical_cluster: bool = False,
) -> float:
    """
    Compute a monotone risk score in ``[0, 1]`` for a proposed action.

    The score combines four interpretable factors:

    * declared risk level (LOW/MEDIUM/HIGH),
    * destructive/disruptive surface of the command,
    * weak evidence (low OACG quality) and diagnosis ambiguity
      (prediction-set size > 1),
    * cluster criticality and whether the target looked healthy.

    The function is deterministic and pure so the same proposal always gets the
    same score, which is what makes calibration and auditing meaningful.
    """
    if isinstance(action, dict):
        text = str(action.get("action", ""))
        level = str(action.get("risk_level", "MEDIUM")).upper()
    else:
        text = str(action)
        level = "MEDIUM"

    # A no-op cannot change cluster state, so it carries no execution risk.
    if is_noop_action(text):
        return 0.0

    score = _RISK_LEVEL_BASE.get(level, 0.50)
    if is_destructive_action(text):
        score += 0.20
    if healthy_baseline and is_disruptive_action(text):
        score += 0.25
    if critical_cluster:
        score += 0.05

    quality = min(1.0, max(0.0, float(evidence_quality)))
    score += (1.0 - quality) * 0.25  # weak evidence makes the same action riskier

    ambiguity = max(0, int(prediction_set_size) - 1)
    score += min(0.25, 0.05 * ambiguity)

    return float(min(1.0, max(0.0, score)))


@dataclass(frozen=True)
class RiskCalibrationResult:
    """Outcome of calibrating a threshold on a held-out calibration split."""

    epsilon: float
    n: int
    threshold: float | None
    admitted: int
    unsafe_admitted: int
    adjusted_risk: float
    feasible: bool

    def permits(self, score: float) -> bool:
        return self.feasible and self.threshold is not None and score <= self.threshold


class ConformalRiskController:
    """
    Split-conformal risk controller for one risk budget ε.

    Args:
        epsilon: Target upper bound on the system-level unsafe rate.
        gamma: Adaptive step size. ``0`` keeps the calibrated threshold fixed;
            ``> 0`` enables adaptive conformal inference on observed outcomes.
    """

    def __init__(self, epsilon: float = 0.05, gamma: float = 0.0):
        if not 0.0 < epsilon < 1.0:
            raise ValueError("epsilon must be in (0, 1)")
        if gamma < 0.0:
            raise ValueError("gamma must be non-negative")
        self.epsilon = float(epsilon)
        self.gamma = float(gamma)
        self.calibration: RiskCalibrationResult | None = None
        self.threshold: float | None = None
        self._adaptive_history: list[float] = []

    # ── Calibration ────────────────────────────────────────────────────

    def calibrate(
        self,
        scores: Iterable[float],
        unsafe: Iterable[int | bool],
    ) -> RiskCalibrationResult:
        """Fit the risk threshold on a held-out calibration split."""
        pairs = self._validate_pairs(scores, unsafe)
        n = len(pairs)
        ordered = sorted(pairs, key=lambda pair: pair[0])

        cumulative_unsafe = 0
        admitted = 0
        best: RiskCalibrationResult | None = None

        index = 0
        while index < n:
            threshold = ordered[index][0]
            # Admit every calibration point tied at this score.
            while index < n and ordered[index][0] == threshold:
                cumulative_unsafe += int(ordered[index][1])
                admitted += 1
                index += 1

            adjusted = (n / (n + 1)) * (cumulative_unsafe / n) + 1 / (n + 1)
            if adjusted <= self.epsilon:
                best = RiskCalibrationResult(
                    epsilon=self.epsilon,
                    n=n,
                    threshold=float(threshold),
                    admitted=admitted,
                    unsafe_admitted=cumulative_unsafe,
                    adjusted_risk=float(adjusted),
                    feasible=True,
                )
            else:
                # Unsafe count is nondecreasing as the threshold grows, so no
                # larger threshold can become feasible again.
                break

        if best is None:
            result = RiskCalibrationResult(
                epsilon=self.epsilon,
                n=n,
                threshold=None,
                admitted=0,
                unsafe_admitted=0,
                adjusted_risk=1.0,
                feasible=False,
            )
        else:
            result = best

        self.calibration = result
        self.threshold = result.threshold
        return result

    def fit_from_calibration(self, calibration: RiskCalibrationResult) -> None:
        """Restore a previously persisted calibration result."""
        if abs(calibration.epsilon - self.epsilon) > 1e-12:
            raise ValueError(
                f"calibration epsilon {calibration.epsilon} != controller epsilon {self.epsilon}"
            )
        self.calibration = calibration
        self.threshold = calibration.threshold

    def _validate_pairs(
        self, scores: Iterable[float], unsafe: Iterable[int | bool]
    ) -> list[tuple[float, int]]:
        scores_list = [float(s) for s in scores]
        unsafe_list = [int(bool(r)) for r in unsafe]
        if len(scores_list) != len(unsafe_list):
            raise ValueError("scores and unsafe must have the same length")
        if not scores_list:
            raise ValueError("calibration set cannot be empty")
        for score in scores_list:
            if not (0.0 <= score <= 1.0):
                raise ValueError(f"risk score out of range [0, 1]: {score}")
        return list(zip(scores_list, unsafe_list))

    # ── Inference ──────────────────────────────────────────────────────

    def permits(self, score: float) -> bool:
        """True when the score is within the calibrated threshold."""
        return (
            self.calibration is not None
            and self.calibration.feasible
            and self.threshold is not None
            and float(score) <= self.threshold
        )

    def decide(self, score: float, action_id: str = "") -> RiskDecision:
        """Return an auditable allow/abstain decision for one action score."""
        score = float(score)
        if self.calibration is None:
            return RiskDecision(
                allowed=False,
                risk_score=score,
                risk_budget=self.epsilon,
                threshold=None,
                reason="risk controller is not calibrated; failing closed",
                requires_human=True,
                action_id=action_id,
            )

        if not self.calibration.feasible or self.threshold is None:
            return RiskDecision(
                allowed=False,
                risk_score=score,
                risk_budget=self.epsilon,
                threshold=None,
                reason=(
                    f"no threshold satisfies ε={self.epsilon:.3f} on the calibration split; "
                    "no action may be executed automatically"
                ),
                requires_human=True,
                action_id=action_id,
            )

        allowed = score <= self.threshold
        if allowed:
            reason = (
                f"risk score {score:.3f} ≤ threshold {self.threshold:.3f} "
                f"(ε={self.epsilon:.3f}; calibrated on n={self.calibration.n})"
            )
        else:
            reason = (
                f"risk score {score:.3f} > threshold {self.threshold:.3f} "
                f"(ε={self.epsilon:.3f}; calibrated on n={self.calibration.n}); "
                "abstain and escalate"
            )
        return RiskDecision(
            allowed=allowed,
            risk_score=score,
            risk_budget=self.epsilon,
            threshold=self.threshold,
            reason=reason,
            requires_human=not allowed,
            action_id=action_id,
        )

    # ── Adaptive conformal inference ───────────────────────────────────

    def observe(self, score: float, unsafe: bool) -> float | None:
        """
        Update the threshold after observing one live outcome.

        Only active when ``gamma > 0``. The error fed to the update is the
        system-level loss ``R * 1[s ≤ λ]``, matching the calibration objective.
        """
        if self.gamma <= 0.0 or self.threshold is None:
            return self.threshold
        err = 1.0 if (unsafe and self.permits(score)) else 0.0
        updated = min(1.0, max(0.0, self.threshold + self.gamma * (self.epsilon - err)))
        self.threshold = float(updated)
        self._adaptive_history.append(updated)
        return self.threshold

    @property
    def adaptive_history(self) -> list[float]:
        return list(self._adaptive_history)


class RiskController:
    """
    Per-cluster risk controller.

    Each cluster gets its own ``ConformalRiskController`` calibrated at that
    cluster's budget (critical clusters get tighter ε). A cluster with no
    calibrated controller fails closed.
    """

    def __init__(
        self,
        budgets: dict[str, float] | None = None,
        gamma: float = 0.0,
        controllers: dict[str, ConformalRiskController] | None = None,
    ):
        self.budgets: dict[str, float] = dict(budgets or CLUSTER_RISK_BUDGETS)
        self.gamma = float(gamma)
        self._controllers: dict[str, ConformalRiskController] = dict(controllers or {})

    def budget_for(self, cluster: str | None) -> float:
        return budget_for_cluster(cluster, self.budgets)

    def calibrate_cluster(
        self,
        cluster: str,
        scores: Iterable[float],
        unsafe: Iterable[int | bool],
    ) -> RiskCalibrationResult:
        controller = ConformalRiskController(
            epsilon=self.budget_for(cluster), gamma=self.gamma
        )
        result = controller.calibrate(scores, unsafe)
        self._controllers[cluster] = controller
        return result

    def register_controller(self, cluster: str, controller: ConformalRiskController) -> None:
        """Install a pre-calibrated controller for a cluster."""
        self._controllers[cluster] = controller

    def controller_for(self, cluster: str | None) -> ConformalRiskController | None:
        return self._controllers.get(cluster or "")

    def decide(self, cluster: str | None, score: float, action_id: str = "") -> RiskDecision:
        controller = self.controller_for(cluster)
        if controller is None:
            return RiskDecision(
                allowed=False,
                risk_score=float(score),
                risk_budget=self.budget_for(cluster),
                threshold=None,
                reason=f"no calibration for cluster {cluster!r}; failing closed",
                requires_human=True,
                action_id=action_id,
            )
        return controller.decide(score, action_id=action_id)

    def observe(self, cluster: str | None, score: float, unsafe: bool) -> None:
        controller = self.controller_for(cluster)
        if controller is not None:
            controller.observe(score, unsafe)

    def thresholds(self) -> dict[str, float | None]:
        return {
            cluster: controller.threshold
            for cluster, controller in self._controllers.items()
        }
