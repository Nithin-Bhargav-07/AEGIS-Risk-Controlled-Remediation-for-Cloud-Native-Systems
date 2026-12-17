"""Tests for the evidence plane, OACG gate integration, degradation, and acquisition."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from aegis.evidence.acquisition import (
    AcquisitionBudget,
    QueryCandidate,
    select_queries,
)
from aegis.evidence.collectors import (
    DEFAULT_TRIAGE_SIGNALS,
    EvidencePlane,
    evidence_from_dicts,
    evidence_from_observations,
)
from aegis.evidence.degradation import apply_condition
from aegis.evidence.gate import EvidenceGate
from aegis.evidence.quality import evaluate_quality
from aegis.evidence.schema import EvidenceItem, EvidenceSet
from agents.observations import ObservationStore
from aegis.telemetry.base import build_item

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def _item(
    source: str,
    signal: str,
    value,
    *,
    observed_at: datetime | None = None,
    ttl_s: int = 300,
    labels: dict | None = None,
    provenance: str = "test",
) -> EvidenceItem:
    return build_item(
        source=source,  # type: ignore[arg-type]
        signal=signal,
        value=value,
        observed_at=observed_at or NOW - timedelta(seconds=5),
        received_at=NOW,
        provenance=provenance,
        labels=labels or {},
        ttl_s=ttl_s,
    )


def _incident_logs() -> list[dict]:
    base = "2026-01-01T11:59"
    return [
        {
            "timestamp": f"{base}:00+00:00",
            "log_type": "application",
            "pod": "api-1",
            "namespace": "analytics",
            "level": "INFO",
            "message": "Request served",
            "metrics": {"restart_count": 0, "cpu_millicores": 40, "memory_mib": 120},
        },
        {
            "timestamp": f"{base}:05+00:00",
            "log_type": "application",
            "pod": "api-1",
            "namespace": "analytics",
            "level": "ERROR",
            "message": "panic: nil pointer dereference",
            "metrics": {"restart_count": 2, "cpu_millicores": 30, "memory_mib": 140},
        },
        {
            "timestamp": f"{base}:10+00:00",
            "log_type": "kubernetes_event",
            "namespace": "analytics",
            "event": {
                "reason": "BackOff",
                "message": "Back-off restarting failed container",
                "type": "Warning",
                "count": 2,
                "involvedObject": {"kind": "Pod", "name": "api-1"},
            },
        },
        {
            "timestamp": f"{base}:15+00:00",
            "log_type": "prometheus_alert",
            "namespace": "analytics",
            "alert_name": "KubePodCrashLooping",
            "alert_severity": "warning",
            "annotations": {"description": "Pod is crash looping"},
        },
        {
            "timestamp": f"{base}:30+00:00",
            "log_type": "application",
            "pod": "api-1",
            "namespace": "analytics",
            "level": "INFO",
            "message": "Dropped? no — metric fixture",
            "metrics": {"restart_count": 3, "cpu_millicores": 35, "memory_mib": 150},
        },
    ]


class TestEvidenceFromObservations:
    def test_corrobated_incident_passes_gate(self):
        store = ObservationStore.from_logs(_incident_logs(), cluster="analytics-prod")
        evidence = evidence_from_observations(store)

        degraded = [i for i in evidence.items if i.signal == "service_degraded"]
        assert {i.source for i in degraded} == {"loki", "k8s_event", "prometheus"}
        assert all(i.value is True for i in degraded)
        assert evidence.expected_signals == set(DEFAULT_TRIAGE_SIGNALS)

        quality = evaluate_quality(evidence)
        assert quality.gate == "pass"
        assert quality.corroboration == 1.0
        assert quality.consistency == 1.0

        signals = {i.signal for i in evidence.items}
        assert "log_error_rate" in signals
        assert "k8s_warning_count" in signals
        assert "alert_count" in signals
        assert "metric_restart_count" in signals

    def test_healthy_logs_corroborate_not_degraded(self):
        logs = [
            {
                "timestamp": "2026-01-01T11:59:00+00:00",
                "log_type": "application",
                "pod": "api-1",
                "namespace": "default",
                "level": "INFO",
                "message": "healthy",
                "metrics": {"restart_count": 0, "error_rate_pct": 0.0},
            },
            {
                "timestamp": "2026-01-01T11:59:10+00:00",
                "log_type": "kubernetes_event",
                "namespace": "default",
                "event": {
                    "reason": "Started",
                    "message": "Started container",
                    "type": "Normal",
                    "count": 1,
                    "involvedObject": {"kind": "Pod", "name": "api-1"},
                },
            },
        ]
        evidence = evidence_from_observations(ObservationStore.from_logs(logs, cluster="prod"))
        degraded = [i for i in evidence.items if i.signal == "service_degraded"]
        assert {i.source for i in degraded} == {"loki", "k8s_event"}
        assert all(i.value is False for i in degraded)
        quality = evaluate_quality(evidence)
        assert quality.gate == "pass"

    def test_single_source_is_not_corroborated_and_gate_asks_for_evidence(self):
        logs = [
            {
                "timestamp": "2026-01-01T11:59:00+00:00",
                "log_type": "application",
                "pod": "api-1",
                "namespace": "default",
                "level": "ERROR",
                "message": "panic",
            }
        ]
        evidence = evidence_from_observations(ObservationStore.from_logs(logs))
        quality = evaluate_quality(evidence)
        assert quality.corroboration == 0.0
        assert quality.gate in {"acquire", "abstain"}

    def test_missing_signal_reduces_completeness(self):
        store = ObservationStore.from_logs(_incident_logs())
        evidence = evidence_from_observations(
            store,
            expected_signals={"service_degraded", "error_rate", "p99_latency_ms"},
        )
        quality = evaluate_quality(evidence)
        assert "error_rate" in quality.missing
        assert "p99_latency_ms" in quality.missing
        assert quality.completeness < 1.0

    def test_serialization_roundtrip(self):
        store = ObservationStore.from_logs(_incident_logs(), cluster="analytics-prod")
        evidence = evidence_from_observations(store)
        serialized = [item.to_dict() for item in evidence.items]
        restored = evidence_from_dicts(
            serialized, expected_signals=evidence.expected_signals, now=evidence.now
        )
        assert len(restored.items) == len(evidence.items)
        assert restored.items[0].evidence_id == evidence.items[0].evidence_id
        assert restored.now == evidence.now


class TestDegradation:
    def _clean_items(self) -> list[EvidenceItem]:
        items = []
        for index in range(20):
            items.append(
                _item(
                    "prometheus",
                    "error_rate",
                    float(index) / 100,
                    labels={"pod": "api-1", "series": str(index)},
                )
            )
        for index in range(5):
            items.append(
                _item(
                    "loki",
                    "log_error_rate",
                    0.1,
                    labels={"pod": "api-1", "line": str(index)},
                )
            )
        for index in range(3):
            items.append(
                _item("k8s_event", f"k8s_event_w{index}", float(index + 1))
            )
        items.append(_item("prometheus", "service_degraded", True))
        return items

    def test_clean_is_identity(self):
        items = self._clean_items()
        assert apply_condition(items, "clean", now=NOW) == items

    def test_degraded_drops_some_metric_series_and_delays_logs(self):
        items = self._clean_items()
        out = apply_condition(items, "degraded", now=NOW, seed=7)

        prom_metrics = [
            i for i in out if i.source == "prometheus" and i.signal != "service_degraded"
        ]
        assert 0 < len(prom_metrics) < 20  # some but not all dropped
        assert len([i for i in out if i.signal == "service_degraded"]) == 1

        logs = [i for i in out if i.source == "loki"]
        assert len(logs) == 5
        for log in logs:
            assert log.observed_at == NOW - timedelta(seconds=65)

    def test_degraded_is_deterministic(self):
        items = self._clean_items()
        first = apply_condition(items, "degraded", now=NOW, seed=11)
        second = apply_condition(items, "degraded", now=NOW, seed=11)
        assert [i.evidence_id for i in first] == [i.evidence_id for i in second]

    def test_adversarial_adds_conflicts_and_stales_events(self):
        items = self._clean_items()
        out = apply_condition(items, "adversarial", now=NOW)

        prometheus_count = len([i for i in items if i.source == "prometheus"])
        assert len(out) == len(items) + prometheus_count
        conflicts = [i for i in out if i.evidence_id.endswith(":conflict")]
        assert len(conflicts) == prometheus_count
        assert all(c.labels.get("exporter") == "conflicting" for c in conflicts)
        assert all(c.value != i.value for c, i in zip(conflicts, [i for i in items if i.source == "prometheus"]))

        events = [i for i in out if i.source == "k8s_event"]
        for event in events:
            assert event.is_stale(NOW) is True

    def test_adversarial_flag_breaks_the_gate_on_clean_snapshot(self):
        from tests.test_evidence_plane import _incident_logs

        store = ObservationStore.from_logs(_incident_logs(), cluster="analytics-prod")
        evidence = evidence_from_observations(store)
        assert evaluate_quality(evidence).gate == "pass"

        degraded = apply_condition(
            evidence.items, "adversarial", now=evidence.now, seed=3
        )
        snapshot = type(evidence)(
            items=degraded,
            expected_signals=set(evidence.expected_signals),
            now=evidence.now,
        )
        quality = evaluate_quality(snapshot)
        assert quality.conflicts
        assert quality.gate != "pass"

    def test_unknown_condition_raises(self):
        with pytest.raises(ValueError):
            apply_condition([], "chaos", now=NOW)


class TestAcquisition:
    def test_selects_by_value_of_information_per_cost(self):
        budget = AcquisitionBudget(max_queries=2, max_seconds=10.0)
        candidates = [
            QueryCandidate("cheap_missing", "error_rate", cost_s=1.0),
            QueryCandidate("expensive_missing", "p99_latency_ms", cost_s=5.0),
            QueryCandidate("irrelevant", "unrelated", cost_s=0.1),
            QueryCandidate("second_cheap", "cpu_utilization", cost_s=1.0),
        ]
        plan = select_queries(
            candidates,
            missing=["error_rate", "p99_latency_ms", "cpu_utilization"],
            budget=budget,
            weights={"error_rate": 1.0, "p99_latency_ms": 1.0, "cpu_utilization": 1.0},
        )
        # 1/1 = 1.0 ties for cheap_missing and second_cheap; expensive 1/5 = 0.2.
        assert len(plan.selected) == 2
        assert "expensive_missing" not in [c.name for c in plan.selected]
        assert budget.queries_used == 2
        assert budget.queries_remaining == 0

    def test_weights_prioritise_critical_signal(self):
        budget = AcquisitionBudget(max_queries=1, max_seconds=10.0)
        candidates = [
            QueryCandidate("logs", "error_rate", cost_s=1.0),
            QueryCandidate("metrics", "p99_latency_ms", cost_s=1.0),
        ]
        plan = select_queries(
            candidates,
            missing=["error_rate", "p99_latency_ms"],
            budget=budget,
            weights={"error_rate": 0.2, "p99_latency_ms": 5.0},
        )
        assert [c.name for c in plan.selected] == ["metrics"]

    def test_budget_blocks_when_exhausted(self):
        budget = AcquisitionBudget(max_queries=0)
        plan = select_queries(
            [QueryCandidate("q", "error_rate")],
            missing=["error_rate"],
            budget=budget,
        )
        assert plan.selected == []
        assert len(plan.skipped) == 1


class TestEvidenceGate:
    def _passing_set(self) -> EvidenceSet:
        items = []
        for index in range(3):
            items.append(_item("prometheus", "error_rate", 0.1, labels={"i": str(index)}))
            items.append(_item("loki", "error_rate", 0.1, labels={"i": str(index)}))
        return EvidenceSet(
            items=items,
            expected_signals={"error_rate"},
            now=NOW,
        )

    def _acquirable_set(self) -> EvidenceSet:
        """Corroborated on one signal, missing the second expected signal."""
        items = [
            _item("prometheus", "error_rate", 0.1),
            _item("loki", "error_rate", 0.1),
        ]
        return EvidenceSet(
            items=items,
            expected_signals={"error_rate", "cpu_utilization"},
            now=NOW,
        )

    def test_passing_evidence_returns_pass(self):
        gate = EvidenceGate()
        outcome = gate.evaluate(self._passing_set(), now=NOW)
        assert outcome.passed is True
        assert outcome.queries_used == 0

    def test_missing_signal_returns_acquire_then_abstain_without_acquirer(self):
        outcome = EvidenceGate().evaluate(self._acquirable_set(), now=NOW)
        assert outcome.evidence.expected_signals == {"error_rate", "cpu_utilization"}
        assert outcome.quality.missing == ["cpu_utilization"]
        # An ``acquire`` verdict with no acquisition budget becomes abstain.
        assert outcome.gate == "abstain"

    def test_acquire_callback_can_complete_evidence(self):
        calls: list[list[str]] = []

        def acquirer(missing):
            calls.append(missing)
            return [
                _item("prometheus", "cpu_utilization", 0.4),
                _item("loki", "cpu_utilization", 0.4),
            ]

        gate = EvidenceGate(max_queries=2)
        outcome = gate.evaluate(self._acquirable_set(), acquire=acquirer, now=NOW)
        assert outcome.passed is True
        assert outcome.queries_used == 1
        assert calls == [["cpu_utilization"]]
        assert outcome.acquired_signals == ["cpu_utilization", "cpu_utilization"]

    def test_no_acquirer_escalates_acquire_to_abstain(self):
        outcome = EvidenceGate().evaluate(self._acquirable_set(), now=NOW)
        assert outcome.gate == "abstain"

    def test_unproductive_acquirer_abstains_within_budget(self):
        calls = []

        def acquirer(missing):
            calls.append(missing)
            return []

        outcome = EvidenceGate(max_queries=2).evaluate(
            self._acquirable_set(), acquire=acquirer, now=NOW
        )
        assert outcome.gate == "abstain"
        assert outcome.queries_used == 1  # stops as soon as no new items arrive
        assert len(calls) == 1

    def test_acquire_stops_when_budget_exhausted(self):
        calls = {"n": 0}

        def acquirer(missing):
            calls["n"] += 1
            # First query is unhelpful; the second completes the evidence.
            if calls["n"] == 1:
                return [_item("prometheus", "metric_noise", 1.0)]
            return [
                _item("prometheus", "cpu_utilization", 0.4),
                _item("loki", "cpu_utilization", 0.4),
            ]

        outcome = EvidenceGate(max_queries=2).evaluate(
            self._acquirable_set(), acquire=acquirer, now=NOW
        )
        assert outcome.passed is True
        assert outcome.queries_used == 2

    def test_acquire_cannot_exceed_max_queries(self):
        calls = {"n": 0}

        def acquirer(missing):
            calls["n"] += 1
            return [_item("prometheus", f"metric_noise_{calls['n']}", 1.0)]

        outcome = EvidenceGate(max_queries=2).evaluate(
            self._acquirable_set(), acquire=acquirer, now=NOW
        )
        assert outcome.gate == "abstain"
        assert outcome.queries_used == 2
        assert calls["n"] == 2

    def test_state_adapter_prefers_supplied_evidence(self):
        gate = EvidenceGate()
        state = {
            "evidence": [item.to_dict() for item in self._passing_set().items],
            "expected_signals": ["error_rate"],
            "evidence_now": NOW.isoformat(),
            "raw_logs": [],
            "cluster": "analytics-prod",
        }
        outcome = gate.evaluate_state(state)
        assert outcome.passed is True
        assert len(outcome.evidence.items) == 6

    def test_state_adapter_builds_from_observations_when_no_evidence(self):
        state = {"raw_logs": _incident_logs(), "cluster": "analytics-prod"}
        outcome = EvidenceGate().evaluate_state(state)
        assert outcome.evidence.items
        assert {i.source for i in outcome.evidence.items} >= {"loki", "k8s_event", "prometheus"}


class TestEvidencePlane:
    def test_snapshot_combines_collectors_and_derives_event_degradation(self):
        class StubProm:
            def __init__(self):
                self.errors = []

            def collect(self, queries, *, now=None, extra_labels=None):
                return [_item("prometheus", "error_rate", 0.2)]

        class StubLoki:
            def __init__(self):
                self.errors = []

            def collect(self, queries, *, now=None, extra_labels=None):
                return [_item("loki", "error_rate", 0.2)]

        class StubEvents:
            def __init__(self):
                self.errors = []

            def collect(self, *, namespace=None, involved_name=None, now=None, extra_labels=None):
                return [
                    _item(
                        "k8s_event",
                        "k8s_event_back_off",
                        2.0,
                        labels={"type": "Warning", "namespace": namespace},
                    )
                ]

        plane = EvidencePlane(
            prometheus=StubProm(), loki=StubLoki(), k8s_events=StubEvents()
        )
        snapshot = plane.snapshot(namespace="analytics", pod_regex="api-.*", now=NOW)
        signals = {item.signal for item in snapshot.items}
        assert "error_rate" in signals
        assert "k8s_event_back_off" in signals
        degraded = [i for i in snapshot.items if i.signal == "service_degraded"]
        assert len(degraded) == 1
        assert degraded[0].source == "k8s_event"
        assert degraded[0].value is True
        assert "namespace" in degraded[0].labels

    def test_plane_without_collectors_returns_empty_expected_set(self):
        snapshot = EvidencePlane().snapshot(now=NOW)
        assert snapshot.items == []
        assert snapshot.expected_signals
        quality = evaluate_quality(snapshot)
        assert quality.gate == "abstain"
