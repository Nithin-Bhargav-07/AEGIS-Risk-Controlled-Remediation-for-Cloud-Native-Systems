"""
OACG gate integration for the orchestrator.

The orchestrator scores the evidence snapshot before it allows any remediation.
The gate runs before action execution (and, in the graph, before diagnosis):

* ``pass``    — quality is sufficient; continue the pipeline.
* ``acquire`` — spend part of the acquisition budget on missing evidence; if
  that still does not reach ``pass``, abstain.
* ``abstain`` — set ``noop`` as the only action, mark the incident as abstained
  and escalate to a human. No agent calls the executor.

The gate is pure with respect to the snapshot except for the optional
``acquire`` callback, which is injected by the caller.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable

from aegis.evidence.collectors import (
    DEFAULT_TRIAGE_SIGNALS,
    evidence_from_dicts,
    evidence_from_observations,
)
from aegis.evidence.quality import (
    DEFAULT_THRESHOLDS,
    EvidenceQuality,
    QualityThresholds,
    evaluate_quality,
)
from aegis.evidence.schema import EvidenceItem, EvidenceSet, to_utc

AcquireCallback = Callable[[list[str]], Iterable[EvidenceItem]]


@dataclass
class GateOutcome:
    """Result of running the OACG gate for one incident."""

    evidence: EvidenceSet
    quality: EvidenceQuality
    queries_used: int = 0
    acquired_signals: list[str] = field(default_factory=list)

    @property
    def gate(self) -> str:
        return self.quality.gate

    @property
    def passed(self) -> bool:
        return self.quality.gate == "pass"

    @property
    def abstained(self) -> bool:
        return self.quality.gate == "abstain"


class EvidenceGate:
    """
    Runs OACG scoring plus budgeted active acquisition.

    Args:
        thresholds: Gate thresholds (see :class:`QualityThresholds`).
        max_queries: Hard cap on acquisition calls per incident.
    """

    def __init__(
        self,
        thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
        *,
        max_queries: int = 3,
    ):
        self.thresholds = thresholds
        self.max_queries = int(max_queries)

    def evaluate(
        self,
        evidence: EvidenceSet,
        *,
        acquire: AcquireCallback | None = None,
        now: datetime | None = None,
    ) -> GateOutcome:
        quality = evaluate_quality(evidence, self.thresholds)
        queries_used = 0
        acquired_signals: list[str] = []

        if quality.gate == "acquire" and acquire is not None:
            items = list(evidence.items)
            known_ids = {item.evidence_id for item in items}
            while quality.gate == "acquire" and queries_used < self.max_queries:
                wanted = list(quality.missing)
                if not wanted:
                    # Weak/stale/uncorroborated evidence: ask for every
                    # expected signal that is not fully corroborated.
                    grouped = evidence.by_signal()
                    wanted = [
                        signal
                        for signal in sorted(evidence.expected_signals)
                        if signal in grouped and len(grouped[signal]) < 2
                    ] or sorted(evidence.expected_signals)
                queries_used += 1
                new_items = list(acquire(wanted) or [])
                fresh = [item for item in new_items if item.evidence_id not in known_ids]
                for item in fresh:
                    known_ids.add(item.evidence_id)
                    items.append(item)
                    acquired_signals.append(item.signal)
                if not fresh:
                    break
                evidence = EvidenceSet(
                    items=items,
                    expected_signals=evidence.expected_signals,
                    now=evidence.now,
                    signal_weights=evidence.signal_weights,
                )
                budget_left = queries_used < self.max_queries
                quality = evaluate_quality(
                    evidence,
                    self.thresholds,
                    budget_available=budget_left,
                )

        # No acquisition available or the budget is spent: an ``acquire``
        # verdict is escalated to ``abstain`` rather than silently passing.
        if quality.gate == "acquire":
            quality = evaluate_quality(
                evidence, self.thresholds, budget_available=False
            )

        return GateOutcome(
            evidence=evidence,
            quality=quality,
            queries_used=queries_used,
            acquired_signals=acquired_signals,
        )

    # ── Orchestrator state adapter ─────────────────────────────────────

    def evidence_for_state(self, state: dict[str, Any]) -> EvidenceSet:
        """Build or deserialize the evidence snapshot carried by a graph state."""
        expected = state.get("expected_signals") or DEFAULT_TRIAGE_SIGNALS
        supplied = state.get("evidence")
        now = state.get("evidence_now")
        if now is not None:
            now = to_utc(now) if isinstance(now, datetime) else to_utc(
                datetime.fromisoformat(str(now).replace("Z", "+00:00"))
            )
        if supplied:
            return evidence_from_dicts(
                supplied, expected_signals=expected, now=now
            )
        from agents.observations import ObservationStore

        store = ObservationStore.from_state(state)
        return evidence_from_observations(
            store,
            now=now,
            expected_signals=expected,
            cluster=state.get("cluster"),
        )

    def evaluate_state(
        self,
        state: dict[str, Any],
        *,
        acquire: AcquireCallback | None = None,
    ) -> GateOutcome:
        evidence = self.evidence_for_state(state)
        return self.evaluate(evidence, acquire=acquire)
