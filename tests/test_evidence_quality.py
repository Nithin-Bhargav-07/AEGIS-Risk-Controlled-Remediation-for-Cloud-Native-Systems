"""Unit tests for the OACG evidence-quality gate."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aegis.evidence.quality import (
    DEFAULT_THRESHOLDS,
    EvidenceQuality,
    QualityThresholds,
    evaluate_quality,
)
from aegis.evidence.schema import EvidenceItem, EvidenceSet

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def make_item(
    evidence_id: str,
    source: str,
    signal: str,
    value: object,
    *,
    age_s: float = 10.0,
    ttl_s: int = 300,
) -> EvidenceItem:
    observed = NOW - timedelta(seconds=age_s)
    return EvidenceItem(
        evidence_id=evidence_id,
        source=source,  # type: ignore[arg-type]
        signal=signal,
        value=value,
        observed_at=observed,
        received_at=NOW,
        provenance=f"test://{source}/{signal}",
        labels={"pod": "demo-pod", "namespace": "default"},
        ttl_s=ttl_s,
    )


def healthy_set() -> EvidenceSet:
    signals = ["cpu_utilization", "memory_utilization", "p99_latency_ms", "error_rate"]
    items: list[EvidenceItem] = []
    for index, signal in enumerate(signals):
        items.append(make_item(f"{signal}-prom", "prometheus", signal, 0.42))
        items.append(make_item(f"{signal}-otel", "otel_trace", signal, 0.42))
    return EvidenceSet(items=items, expected_signals=set(signals), now=NOW)


def test_healthy_evidence_passes_gate() -> None:
    quality = evaluate_quality(healthy_set())

    assert quality.gate == "pass"
    assert quality.completeness == pytest.approx(1.0)
    assert quality.consistency == pytest.approx(1.0)
    assert quality.corroboration == pytest.approx(1.0)
    assert quality.freshness > 0.95
    assert quality.overall > 0.95
    assert quality.missing == []
    assert quality.conflicts == []
    assert quality.stale == []


def test_missing_signals_lower_completeness_and_request_more_evidence() -> None:
    evidence = healthy_set()
    evidence.items = [item for item in evidence.items if item.signal == "cpu_utilization"]

    quality = evaluate_quality(evidence)

    assert quality.completeness == pytest.approx(0.25)
    assert quality.missing == ["error_rate", "memory_utilization", "p99_latency_ms"]
    assert quality.gate == "acquire"


def test_stale_evidence_is_flagged_and_penalised() -> None:
    stale = make_item(
        "cpu-old",
        "prometheus",
        "cpu_utilization",
        0.9,
        age_s=600.0,
        ttl_s=300,
    )
    evidence = EvidenceSet(
        items=[stale],
        expected_signals={"cpu_utilization"},
        now=NOW,
    )

    quality = evaluate_quality(evidence)

    assert "cpu_utilization" in quality.stale
    assert quality.freshness < 0.5
    assert quality.gate == "abstain"


def test_conflicting_sources_lower_consistency() -> None:
    left = make_item("cpu-prom", "prometheus", "cpu_utilization", 100.0)
    right = make_item("cpu-loki", "loki", "cpu_utilization", 200.0)
    evidence = EvidenceSet(
        items=[left, right],
        expected_signals={"cpu_utilization"},
        now=NOW,
    )

    quality = evaluate_quality(evidence)

    assert quality.consistency == pytest.approx(0.0)
    assert quality.conflicts == ["cpu_utilization"]
    assert quality.gate == "abstain"


def test_numeric_tolerance_accepts_small_differences() -> None:
    left = make_item("cpu-prom", "prometheus", "cpu_utilization", 100.0)
    right = make_item("cpu-loki", "loki", "cpu_utilization", 110.0)
    evidence = EvidenceSet(
        items=[left, right],
        expected_signals={"cpu_utilization"},
        now=NOW,
    )

    quality = evaluate_quality(evidence)

    assert quality.consistency == pytest.approx(1.0)
    assert quality.conflicts == []


def test_single_source_is_not_corroborated() -> None:
    evidence = EvidenceSet(
        items=[
            make_item("cpu-prom", "prometheus", "cpu_utilization", 0.7),
            make_item("mem-prom", "prometheus", "memory_utilization", 0.6),
        ],
        expected_signals={"cpu_utilization", "memory_utilization"},
        now=NOW,
    )

    quality = evaluate_quality(evidence)

    assert quality.corroboration == pytest.approx(0.0)
    assert quality.gate == "abstain"


def test_empty_evidence_abstains() -> None:
    evidence = EvidenceSet(
        items=[],
        expected_signals={"cpu_utilization"},
        now=NOW,
    )

    quality = evaluate_quality(evidence)

    assert quality.completeness == pytest.approx(0.0)
    assert quality.freshness == pytest.approx(0.0)
    assert quality.corroboration == pytest.approx(0.0)
    assert quality.overall == pytest.approx(0.0)
    assert quality.gate == "abstain"
    assert quality.missing == ["cpu_utilization"]


def test_no_budget_cannot_request_more_evidence() -> None:
    evidence = healthy_set()
    evidence.items = [item for item in evidence.items if item.signal == "cpu_utilization"]

    quality = evaluate_quality(evidence, budget_available=False)

    assert quality.gate == "abstain"


def test_custom_thresholds_can_make_the_gate_stricter() -> None:
    strict = QualityThresholds(
        pass_overall=0.99,
        pass_min_dimension=0.99,
        acquire_overall=0.90,
    )

    quality = evaluate_quality(healthy_set(), thresholds=strict)

    # The healthy set is near-perfect but not 0.99 on every dimension.
    assert quality.gate in {"acquire", "abstain"}


def test_quality_serialises_for_audit() -> None:
    quality = evaluate_quality(healthy_set())
    payload = quality.to_dict()

    assert isinstance(payload, dict)
    assert payload["gate"] == "pass"
    assert "completeness" in payload
    assert payload["details"]["item_count"] == 8


def test_freshness_half_life_is_ttl() -> None:
    fresh = make_item("fresh", "prometheus", "cpu", 1.0, age_s=0, ttl_s=300)
    half = make_item("half", "prometheus", "cpu", 1.0, age_s=300, ttl_s=300)

    assert fresh.freshness(NOW) == pytest.approx(1.0)
    assert half.freshness(NOW) == pytest.approx(0.5)


def test_min_dimension_reports_weakest_score() -> None:
    quality = EvidenceQuality(
        completeness=0.9,
        freshness=0.8,
        consistency=0.7,
        corroboration=0.6,
        overall=0.75,
        gate="pass",
    )

    assert quality.min_dimension == pytest.approx(0.6)


def test_default_thresholds_are_sane() -> None:
    assert DEFAULT_THRESHOLDS.pass_overall > DEFAULT_THRESHOLDS.acquire_overall
    assert 0.0 < DEFAULT_THRESHOLDS.pass_min_dimension < 1.0
