"""
Typed evidence records for AEGIS.

Every observation carries its source, timestamps, provenance, labels, and TTL.
The quality gate in :mod:`aegis.evidence.quality` reads these records and never
reaches back into the source system, so the same evidence snapshot can be
replayed, audited, and scored deterministically.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

EvidenceSource = Literal[
    "prometheus",
    "loki",
    "otel_trace",
    "k8s_event",
    "health",
    "other",
]


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def to_utc(value: datetime) -> datetime:
    """Normalise a datetime to timezone-aware UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_time(value: Any) -> datetime:
    """Parse an ISO-8601 string or datetime into a UTC datetime."""
    if isinstance(value, datetime):
        return to_utc(value)
    text = str(value).replace("Z", "+00:00")
    return to_utc(datetime.fromisoformat(text))


@dataclass(frozen=True)
class EvidenceItem:
    """
    A single observation.

    Attributes:
        evidence_id: Stable identifier for audit and deduplication.
        source: Which system produced the observation.
        signal: Canonical signal name, e.g. ``cpu_utilization``.
        value: Numeric or categorical observation.
        observed_at: When the source observed the value.
        received_at: When AEGIS received the value.
        provenance: Query or API path that produced the observation.
        labels: Entity labels (pod, namespace, service, node).
        ttl_s: Age at which the observation is considered stale.
    """

    evidence_id: str
    source: EvidenceSource
    signal: str
    value: Any
    observed_at: datetime
    received_at: datetime
    provenance: str
    labels: dict[str, str] = field(default_factory=dict)
    ttl_s: int = 300

    def __post_init__(self) -> None:
        if not self.evidence_id:
            raise ValueError("evidence_id must be non-empty")
        if not self.signal:
            raise ValueError("signal must be non-empty")
        if self.ttl_s <= 0:
            raise ValueError("ttl_s must be positive")
        if not isinstance(self.observed_at, datetime):
            raise TypeError("observed_at must be a datetime")
        if not isinstance(self.received_at, datetime):
            raise TypeError("received_at must be a datetime")

    def to_dict(self) -> dict[str, Any]:
        """Serialise for audit logs, API responses, and experiment records."""
        return {
            "evidence_id": self.evidence_id,
            "source": self.source,
            "signal": self.signal,
            "value": self.value,
            "observed_at": self.observed_at.isoformat(),
            "received_at": self.received_at.isoformat(),
            "provenance": self.provenance,
            "labels": dict(self.labels),
            "ttl_s": self.ttl_s,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "EvidenceItem":
        """Inverse of :meth:`to_dict`; accepts ISO-8601 timestamps."""
        return cls(
            evidence_id=str(row["evidence_id"]),
            source=row["source"],
            signal=str(row["signal"]),
            value=row.get("value"),
            observed_at=_parse_time(row["observed_at"]),
            received_at=_parse_time(row["received_at"]),
            provenance=str(row.get("provenance", "")),
            labels={str(k): str(v) for k, v in (row.get("labels") or {}).items()},
            ttl_s=int(row.get("ttl_s", 300)),
        )

    @property
    def age_seconds(self) -> float:
        """Age of the observation at receipt time, clamped at zero."""
        delta = to_utc(self.received_at) - to_utc(self.observed_at)
        return max(0.0, delta.total_seconds())

    def is_stale(self, now: datetime) -> bool:
        """True when the observation is older than its TTL at ``now``."""
        delta = to_utc(now) - to_utc(self.observed_at)
        return delta.total_seconds() > self.ttl_s

    def freshness(self, now: datetime) -> float:
        """
        Exponential freshness in ``[0, 1]``.

        The half-life equals ``ttl_s``: at age 0 the score is 1.0, at age
        ``ttl_s`` it is 0.5, and it decays smoothly beyond that.
        """
        delta = to_utc(now) - to_utc(self.observed_at)
        age = max(0.0, delta.total_seconds())
        return float(0.5 ** (age / self.ttl_s))


@dataclass
class EvidenceSet:
    """
    The evidence available at decision time.

    ``expected_signals`` is the set of observations the current hypothesis
    class requires. ``signal_weights`` lets callers emphasise safety-critical
    signals; unweighted signals default to 1.0.
    """

    items: list[EvidenceItem]
    expected_signals: set[str] = field(default_factory=set)
    now: datetime = field(default_factory=utc_now)
    signal_weights: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "now", to_utc(self.now))
        self.expected_signals = set(self.expected_signals)
        for signal, weight in self.signal_weights.items():
            if weight <= 0:
                raise ValueError(f"signal weight for {signal!r} must be positive")

    def by_signal(self) -> dict[str, list[EvidenceItem]]:
        """Group evidence items by canonical signal name."""
        grouped: dict[str, list[EvidenceItem]] = {}
        for item in self.items:
            grouped.setdefault(item.signal, []).append(item)
        return grouped

    def weight_for(self, signal: str) -> float:
        """Return the configured weight for a signal (default 1.0)."""
        return self.signal_weights.get(signal, 1.0)
