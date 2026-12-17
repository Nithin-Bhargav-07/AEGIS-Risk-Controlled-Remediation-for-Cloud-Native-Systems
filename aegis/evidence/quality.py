"""
OACG — Observability-Aware Confidence Gate.

Scores an :class:`~aegis.evidence.schema.EvidenceSet` along four dimensions:

1. **Completeness** — are the signals the hypothesis needs actually present?
2. **Freshness** — are they recent relative to each source's TTL?
3. **Consistency** — do independent observations of the same signal agree?
4. **Corroboration** — is each signal supported by more than one source?

The four subscores combine into a weighted geometric mean. A zero in any
dimension collapses the overall score, which is intentional: strong evidence
from one dimension must not mask a missing or contradictory dimension.

The gate returns one of three decisions:

* ``pass``    — proceed to diagnosis and planning.
* ``acquire`` — spend part of the evidence budget on more observations.
* ``abstain`` — hand the incident to a human instead of guessing.

This module is deliberately pure: it takes an evidence snapshot and returns a
score. It does not call Prometheus, Loki, Kubernetes, or an LLM, so it can be
unit-tested and replayed exactly.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from aegis.evidence.schema import EvidenceItem, EvidenceSet

GateDecision = Literal["pass", "acquire", "abstain"]

# Weights sum to 1.0. Completeness and freshness dominate because a confident
# diagnosis on missing or old data is the failure mode OACG exists to prevent.
DIMENSION_WEIGHTS: dict[str, float] = {
    "completeness": 0.35,
    "freshness": 0.25,
    "consistency": 0.20,
    "corroboration": 0.20,
}


@dataclass(frozen=True)
class QualityThresholds:
    """Tunable gate thresholds. Defaults are the starting point, not gospel."""

    pass_overall: float = 0.70
    pass_min_dimension: float = 0.50
    acquire_overall: float = 0.40
    numeric_tolerance: float = 0.20


DEFAULT_THRESHOLDS = QualityThresholds()


@dataclass
class EvidenceQuality:
    """The result of scoring one evidence snapshot."""

    completeness: float
    freshness: float
    consistency: float
    corroboration: float
    overall: float
    gate: GateDecision
    missing: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def min_dimension(self) -> float:
        """The weakest of the four subscores."""
        return min(
            self.completeness,
            self.freshness,
            self.consistency,
            self.corroboration,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialise for audit logs, API responses, and experiment records."""
        return asdict(self)


def evaluate_quality(
    evidence: EvidenceSet,
    thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
    *,
    budget_available: bool = True,
) -> EvidenceQuality:
    """
    Score an evidence set and decide whether to pass, acquire, or abstain.

    Args:
        evidence: The snapshot to score.
        thresholds: Gate thresholds and numeric comparison tolerance.
        budget_available: When false, the gate can never return ``acquire``;
            an otherwise acquirable snapshot becomes ``abstain``.
    """
    grouped = evidence.by_signal()
    expected = set(evidence.expected_signals)
    now = evidence.now

    missing = sorted(expected - set(grouped))
    stale = sorted({item.signal for item in evidence.items if item.is_stale(now)})
    conflicts = _find_conflicts(grouped, thresholds.numeric_tolerance)

    completeness = _completeness(evidence, grouped, expected)
    freshness = _freshness(evidence, grouped, expected)
    consistency = _consistency(grouped, thresholds.numeric_tolerance)
    corroboration = _corroboration(evidence, grouped, expected)

    overall = _weighted_geometric_mean(
        {
            "completeness": completeness,
            "freshness": freshness,
            "consistency": consistency,
            "corroboration": corroboration,
        }
    )

    min_dimension = min(completeness, freshness, consistency, corroboration)
    if overall >= thresholds.pass_overall and min_dimension >= thresholds.pass_min_dimension:
        gate: GateDecision = "pass"
    elif overall >= thresholds.acquire_overall and budget_available:
        gate = "acquire"
    else:
        gate = "abstain"

    return EvidenceQuality(
        completeness=completeness,
        freshness=freshness,
        consistency=consistency,
        corroboration=corroboration,
        overall=overall,
        gate=gate,
        missing=missing,
        conflicts=conflicts,
        stale=stale,
        details={
            "item_count": len(evidence.items),
            "expected_signals": sorted(expected),
            "observed_signals": sorted(grouped),
            "sources": sorted({item.source for item in evidence.items}),
            "dimension_weights": dict(DIMENSION_WEIGHTS),
            "thresholds": asdict(thresholds),
            "budget_available": budget_available,
        },
    )


# ─────────────────────────────────────────────────────────────────────────────
# Dimension computations
# ─────────────────────────────────────────────────────────────────────────────


def _completeness(
    evidence: EvidenceSet,
    grouped: dict[str, list[EvidenceItem]],
    expected: set[str],
) -> float:
    """Weighted fraction of expected signals that have at least one observation."""
    if not expected:
        return 1.0 if evidence.items else 0.0

    total_weight = sum(evidence.weight_for(signal) for signal in expected)
    if total_weight <= 0:
        return 0.0
    present_weight = sum(
        evidence.weight_for(signal) for signal in expected if signal in grouped
    )
    return _clamp(present_weight / total_weight)


def _freshness(
    evidence: EvidenceSet,
    grouped: dict[str, list[EvidenceItem]],
    expected: set[str],
) -> float:
    """
    Weighted mean freshness across expected signals.

    For each expected signal we use its freshest observation. A missing signal
    contributes zero, so completeness and freshness are related but not
    identical: a signal can be present yet stale.
    """
    now = evidence.now

    if expected:
        total_weight = sum(evidence.weight_for(signal) for signal in expected)
        if total_weight <= 0:
            return 0.0
        weighted = 0.0
        for signal in expected:
            items = grouped.get(signal, [])
            if not items:
                continue
            best = max(item.freshness(now) for item in items)
            weighted += evidence.weight_for(signal) * best
        return _clamp(weighted / total_weight)

    if not evidence.items:
        return 0.0
    return _clamp(sum(item.freshness(now) for item in evidence.items) / len(evidence.items))


def _consistency(
    grouped: dict[str, list[EvidenceItem]],
    tolerance: float,
) -> float:
    """
    Fraction of comparable observation pairs that agree.

    A pair is comparable when both items describe the same signal. Numeric
    values may differ by up to ``tolerance`` (relative); categorical values
    must match after case and whitespace normalisation.
    """
    comparable_pairs = 0
    conflicting_pairs = 0

    for items in grouped.values():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                comparable_pairs += 1
                if _values_conflict(items[i].value, items[j].value, tolerance):
                    conflicting_pairs += 1

    if comparable_pairs == 0:
        return 1.0
    return _clamp(1.0 - (conflicting_pairs / comparable_pairs))


def _corroboration(
    evidence: EvidenceSet,
    grouped: dict[str, list[EvidenceItem]],
    expected: set[str],
) -> float:
    """
    Fraction of relevant signals observed by at least two independent sources.

    ``source`` is the current independence proxy. When the provenance graph is
    added, replace this with provenance-root independence so two queries to the
    same backend do not count as corroboration.
    """
    relevant = expected & set(grouped) if expected else set(grouped)
    if not relevant:
        return 0.0

    corroborated = 0
    for signal in relevant:
        sources = {item.source for item in grouped[signal]}
        if len(sources) >= 2:
            corroborated += 1

    return _clamp(corroborated / len(relevant))


def _find_conflicts(
    grouped: dict[str, list[EvidenceItem]],
    tolerance: float,
) -> list[str]:
    """Return the sorted signals that contain at least one conflicting pair."""
    conflicting: set[str] = set()
    for signal, items in grouped.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if _values_conflict(items[i].value, items[j].value, tolerance):
                    conflicting.add(signal)
                    break
            if signal in conflicting:
                break
    return sorted(conflicting)


# ─────────────────────────────────────────────────────────────────────────────
# Small numeric helpers
# ─────────────────────────────────────────────────────────────────────────────


def _values_conflict(a: Any, b: Any, tolerance: float) -> bool:
    """Compare two observations without assuming a common type."""
    if _is_number(a) and _is_number(b):
        denominator = max(abs(float(a)), abs(float(b)), 1e-9)
        return abs(float(a) - float(b)) / denominator > tolerance

    if isinstance(a, bool) and isinstance(b, bool):
        return a is not b

    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() != b.strip().lower()

    if type(a) is not type(b):
        return True

    return a != b


def _is_number(value: Any) -> bool:
    """True for ints/floats, excluding bools."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _weighted_geometric_mean(scores: dict[str, float]) -> float:
    """Weighted geometric mean; a zero dimension collapses the result."""
    if not scores:
        return 0.0
    total_weight = sum(DIMENSION_WEIGHTS[name] for name in scores)
    if total_weight <= 0:
        return 0.0
    if any(_clamp(score) <= 0.0 for score in scores.values()):
        return 0.0
    log_sum = 0.0
    for name, score in scores.items():
        log_sum += DIMENSION_WEIGHTS[name] * math.log(_clamp(score))
    return _clamp(math.exp(log_sum / total_weight))


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    """Clamp a float into ``[low, high]``."""
    return max(low, min(high, float(value)))
