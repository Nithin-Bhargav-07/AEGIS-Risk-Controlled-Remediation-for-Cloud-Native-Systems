"""
Post-remediation verification by non-inferiority testing.

The verifier never inspects the action text and never keyword-matches. It
receives two sets of shadow-traffic samples — a pre-incident baseline and the
post-action window — and certifies recovery only when:

1. the post-action SLOs are met (error rate, p99 latency, availability), and
2. the post-action error rate and latency are statistically non-inferior to the
   baseline at a margin, using a one-sided bootstrap test at level ``alpha``.

The test is a union-intersection test: both endpoints must reject inferiority,
so the reported p-value is the maximum of the per-endpoint p-values.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np

from aegis.twin.slo import SLODefinition, compute_sli, evaluate_slo


@dataclass(frozen=True)
class NonInferiorityResult:
    """Result of one one-sided bootstrap non-inferiority test."""

    effect_size: float  # post_mean - baseline_mean in the "higher is better" direction
    p_value: float
    lower_ci: float
    upper_ci: float
    margin: float
    alpha: float
    verified: bool
    n_baseline: int
    n_post: int


@dataclass(frozen=True)
class RecoveryCertificate:
    """
    The artifact emitted after digital-twin verification.

    ``verified`` is true only when SLOs are met and non-inferiority holds on
    every endpoint. ``p_value`` is the conservative (max) endpoint p-value and
    ``confidence`` is ``1 - p_value``.
    """

    incident_id: str
    action_id: str
    verified: bool
    slo_before: dict[str, float]
    slo_after: dict[str, float]
    effect_size: float
    p_value: float
    confidence: float
    window_s: int
    signed_at: datetime
    violations: tuple[str, ...] = field(default_factory=tuple)
    method: str = "bootstrap-noninferiority"


def non_inferiority_test(
    baseline: Sequence[float],
    post: Sequence[float],
    *,
    margin: float,
    alpha: float = 0.05,
    higher_is_better: bool = True,
    n_bootstrap: int = 2000,
    seed: int = 0,
) -> NonInferiorityResult:
    """
    One-sided bootstrap non-inferiority test.

    ``H0``: post is worse than baseline by at least ``margin``.
    ``H1``: post is not worse than baseline by more than ``margin``.

    The statistic is ``d = mean(post) - mean(baseline)`` in the direction where
    higher is better. Non-inferiority holds when the lower bootstrap quantile of
    ``d`` is greater than ``-margin`` (equivalently ``p_value < alpha``).
    """
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    if margin < 0.0:
        raise ValueError("margin must be non-negative")

    base = np.asarray(baseline, dtype=float)
    after = np.asarray(post, dtype=float)
    if base.size == 0 or after.size == 0:
        raise ValueError("baseline and post samples must be non-empty")

    sign = 1.0 if higher_is_better else -1.0
    base = sign * base
    after = sign * after
    observed = float(after.mean() - base.mean())

    rng = np.random.default_rng(seed)
    n_boot = max(1, int(n_bootstrap))
    resampled_base = rng.choice(base, size=(n_boot, base.size), replace=True).mean(axis=1)
    resampled_post = rng.choice(after, size=(n_boot, after.size), replace=True).mean(axis=1)
    diffs = resampled_post - resampled_base

    p_value = float(np.mean(diffs <= -margin))
    lower_ci = float(np.quantile(diffs, alpha))
    upper_ci = float(np.quantile(diffs, 1.0 - alpha))
    verified = p_value < alpha

    return NonInferiorityResult(
        effect_size=observed,
        p_value=p_value,
        lower_ci=lower_ci,
        upper_ci=upper_ci,
        margin=float(margin),
        alpha=float(alpha),
        verified=verified,
        n_baseline=int(base.size),
        n_post=int(after.size),
    )


def _error_series(samples: Sequence[dict[str, Any]]) -> np.ndarray:
    return np.array([1.0 if row.get("error") else 0.0 for row in samples], dtype=float)


def _latency_series(samples: Sequence[dict[str, Any]]) -> np.ndarray:
    return np.array([float(row.get("latency_ms", 0.0)) for row in samples], dtype=float)


def certify_recovery(
    incident_id: str,
    action_id: str,
    baseline_samples: Sequence[dict[str, Any]],
    post_samples: Sequence[dict[str, Any]],
    *,
    slo: SLODefinition | None = None,
    error_margin: float = 0.02,
    latency_margin_ms: float = 25.0,
    alpha: float = 0.05,
    window_s: int = 300,
    n_bootstrap: int = 2000,
    seed: int = 0,
    signed_at: datetime | None = None,
) -> RecoveryCertificate:
    """Run SLO checks and non-inferiority tests and sign a recovery certificate."""
    definition = slo or SLODefinition()
    before = compute_sli(baseline_samples)
    after = compute_sli(post_samples)
    slo_result = evaluate_slo(after, definition)

    error_test = non_inferiority_test(
        _error_series(baseline_samples),
        _error_series(post_samples),
        margin=error_margin,
        alpha=alpha,
        higher_is_better=False,
        n_bootstrap=n_bootstrap,
        seed=seed,
    )
    latency_test = non_inferiority_test(
        _latency_series(baseline_samples),
        _latency_series(post_samples),
        margin=latency_margin_ms,
        alpha=alpha,
        higher_is_better=False,
        n_bootstrap=n_bootstrap,
        seed=seed + 1,
    )

    violations = list(slo_result.violations)
    if not error_test.verified:
        violations.append(
            f"error_rate non-inferiority failed (p={error_test.p_value:.4f}, "
            f"margin={error_margin:.4f})"
        )
    if not latency_test.verified:
        violations.append(
            f"p99 latency non-inferiority failed (p={latency_test.p_value:.4f}, "
            f"margin={latency_margin_ms:.1f}ms)"
        )

    p_value = float(max(error_test.p_value, latency_test.p_value))
    verified = slo_result.met and error_test.verified and latency_test.verified
    timestamp = signed_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    return RecoveryCertificate(
        incident_id=incident_id,
        action_id=action_id,
        verified=verified,
        slo_before=before.as_dict(),
        slo_after=after.as_dict(),
        effect_size=float(after.error_rate - before.error_rate),
        p_value=p_value,
        confidence=float(1.0 - p_value),
        window_s=int(window_s),
        signed_at=timestamp,
        violations=tuple(violations),
        method="bootstrap-noninferiority",
    )
