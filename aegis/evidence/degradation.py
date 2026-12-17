"""
Observability degradation conditions for OACG experiments.

The evaluation plan compares three telemetry conditions:

* **clean** — every source reports normally.
* **degraded** — 30% of metric series are dropped and log observations are
  delayed by 60 seconds before arriving.
* **adversarial** — one metric has a contradictory duplicate and Kubernetes
  events are stale (older than their TTL).

The transforms are deterministic: drop decisions are derived from a hash of the
evidence id and a seed, so the same snapshot and seed always produce the same
degraded snapshot.
"""
from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Iterable

from aegis.evidence.schema import EvidenceItem, to_utc

CONDITIONS = ("clean", "degraded", "adversarial")
METRIC_DROP_FRACTION = 0.30
LOG_DELAY_S = 60
STALE_EVENT_AGE_S = 1200


def _rank(evidence_id: str, seed: int) -> float:
    digest = hashlib.sha256(f"{seed}:{evidence_id}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / float(0xFFFFFFFF)


def apply_condition(
    items: Iterable[EvidenceItem],
    condition: str,
    *,
    now: datetime,
    seed: int = 0,
    drop_fraction: float = METRIC_DROP_FRACTION,
) -> list[EvidenceItem]:
    """Return a new item list transformed for ``condition``."""
    if condition not in CONDITIONS:
        raise ValueError(f"unknown observability condition: {condition!r}")
    reference = to_utc(now)
    rows = list(items)
    if condition == "clean":
        return rows

    out: list[EvidenceItem] = []
    if condition == "degraded":
        for item in rows:
            if item.source == "prometheus" and item.signal != "service_degraded":
                if _rank(item.evidence_id, seed) < drop_fraction:
                    continue
            if item.source == "loki":
                # A delayed log arrives with an older observation timestamp.
                delayed_obs = item.observed_at - timedelta(seconds=LOG_DELAY_S)
                item = replace(item, observed_at=delayed_obs)
            out.append(item)
        return out

    # adversarial: a contradictory duplicate for every Prometheus series and
    # stale Kubernetes events (older than their TTL).
    for item in rows:
        if item.source == "k8s_event":
            item = replace(
                item,
                observed_at=reference - timedelta(seconds=STALE_EVENT_AGE_S),
            )
        out.append(item)
        if item.source == "prometheus":
            if isinstance(item.value, bool):
                contradicting_value: object = not item.value
            elif isinstance(item.value, (int, float)):
                value = float(item.value)
                contradicting_value = value * 5.0 if abs(value) > 1e-9 else 5.0
            else:
                continue
            out.append(
                replace(
                    item,
                    evidence_id=f"{item.evidence_id}:conflict",
                    value=contradicting_value,
                    provenance=f"{item.provenance} [conflicting exporter]",
                    labels={**item.labels, "exporter": "conflicting"},
                )
            )
    return out
