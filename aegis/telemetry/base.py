"""
Shared plumbing for telemetry collectors.

Collectors do one job: translate a source API response into
:class:`~aegis.evidence.schema.EvidenceItem` records with timestamps,
provenance, labels, and TTL. They never score evidence and never call an LLM;
the OACG gate in :mod:`aegis.evidence.quality` does the scoring.

A single source failing must not crash a whole evidence collection. Each
collector records failures in ``errors`` and returns whatever it could read, so
the quality gate sees the missing signals and can request acquisition or
abstain.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from aegis.evidence.schema import EvidenceItem, EvidenceSource


class TelemetryError(RuntimeError):
    """A telemetry backend returned an error or an unexpected payload."""


class TelemetryUnavailable(TelemetryError):
    """The telemetry backend could not be reached or the tool is not installed."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def make_evidence_id(
    source: str,
    signal: str,
    labels: dict[str, str],
    observed_at: datetime,
) -> str:
    """Build a stable, collision-resistant identifier for an observation."""
    payload = json.dumps(
        {
            "source": source,
            "signal": signal,
            "labels": labels,
            "observed_at": observed_at.astimezone(timezone.utc).isoformat(),
        },
        sort_keys=True,
        default=str,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{source}:{signal}:{digest}"


def build_item(
    *,
    source: EvidenceSource,
    signal: str,
    value: Any,
    observed_at: datetime,
    received_at: datetime,
    provenance: str,
    labels: dict[str, str] | None = None,
    ttl_s: int = 120,
) -> EvidenceItem:
    """Create an :class:`EvidenceItem` with a deterministic id."""
    label_map = {str(k): str(v) for k, v in (labels or {}).items() if v is not None}
    observed = observed_at if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
    received = received_at if received_at.tzinfo else received_at.replace(tzinfo=timezone.utc)
    return EvidenceItem(
        evidence_id=make_evidence_id(source, signal, label_map, observed),
        source=source,
        signal=signal,
        value=value,
        observed_at=observed.astimezone(timezone.utc),
        received_at=received.astimezone(timezone.utc),
        provenance=provenance,
        labels=label_map,
        ttl_s=int(ttl_s),
    )
