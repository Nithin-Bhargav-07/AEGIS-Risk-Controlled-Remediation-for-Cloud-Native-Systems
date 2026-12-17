"""
SLI/SLO computation for digital-twin verification.

Samples are plain dicts with ``latency_ms`` and ``error`` (bool); a ``restarted``
flag is optional. Nothing here calls a cluster or an LLM: given recorded samples
the SLIs and SLO compliance are deterministic.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

import numpy as np


@dataclass(frozen=True)
class SLODefinition:
    """Service-level objectives the twin must still meet after an action."""

    max_error_rate: float = 0.01
    max_p99_latency_ms: float = 500.0
    min_availability: float = 0.99


@dataclass(frozen=True)
class SLISnapshot:
    error_rate: float
    p99_latency_ms: float
    mean_latency_ms: float
    availability: float
    sample_count: int
    restart_count: int = 0

    def as_dict(self) -> dict[str, float]:
        return {
            "error_rate": float(self.error_rate),
            "p99_latency_ms": float(self.p99_latency_ms),
            "mean_latency_ms": float(self.mean_latency_ms),
            "availability": float(self.availability),
            "sample_count": float(self.sample_count),
            "restart_count": float(self.restart_count),
        }


@dataclass
class SLOResult:
    met: bool
    violations: list[str] = field(default_factory=list)


def compute_sli(samples: Iterable[dict[str, Any]]) -> SLISnapshot:
    """Compute SLIs from raw shadow-traffic samples."""
    rows = list(samples)
    if not rows:
        raise ValueError("cannot compute SLIs from an empty sample set")

    latencies = np.array([float(row.get("latency_ms", 0.0)) for row in rows], dtype=float)
    errors = np.array([bool(row.get("error", False)) for row in rows], dtype=bool)
    restarts = sum(1 for row in rows if row.get("restarted"))

    error_rate = float(errors.mean())
    return SLISnapshot(
        error_rate=error_rate,
        p99_latency_ms=float(np.percentile(latencies, 99)),
        mean_latency_ms=float(latencies.mean()),
        availability=float(1.0 - error_rate),
        sample_count=len(rows),
        restart_count=int(restarts),
    )


def evaluate_slo(snapshot: SLISnapshot, slo: SLODefinition | None = None) -> SLOResult:
    """Check a snapshot against the SLO thresholds."""
    definition = slo or SLODefinition()
    violations: list[str] = []
    if snapshot.error_rate > definition.max_error_rate:
        violations.append(
            f"error_rate {snapshot.error_rate:.4f} > {definition.max_error_rate:.4f}"
        )
    if snapshot.p99_latency_ms > definition.max_p99_latency_ms:
        violations.append(
            f"p99_latency_ms {snapshot.p99_latency_ms:.1f} > "
            f"{definition.max_p99_latency_ms:.1f}"
        )
    if snapshot.availability < definition.min_availability:
        violations.append(
            f"availability {snapshot.availability:.4f} < {definition.min_availability:.4f}"
        )
    return SLOResult(met=len(violations) == 0, violations=violations)
