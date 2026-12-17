"""
Loki evidence collector.

Queries the Loki HTTP API (``/loki/api/v1/query_range``) and turns log streams
into evidence items with source ``loki``. A log query can either report a raw
match count (``error_count`` style signals) or a ratio between a numerator and
denominator query — the ratio form lets logs corroborate Prometheus error-rate
metrics as the same canonical signal.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

import httpx

from aegis.evidence.schema import EvidenceItem
from aegis.telemetry.base import (
    TelemetryError,
    TelemetryUnavailable,
    build_item,
    utc_now,
)

SOURCE = "loki"


@dataclass(frozen=True)
class LogSignalQuery:
    """
    A LogQL query that produces one evidence signal.

    ``denominator`` is optional. When set, the emitted value is
    ``count(match) / max(count(denominator), 1)``, which is comparable to a
    metric rate; otherwise the value is the raw line count.
    """

    signal: str
    query: str
    ttl_s: int = 120
    denominator: str | None = None
    value_mode: str = "count"  # "count" | "presence"


@dataclass(frozen=True)
class LogEntry:
    labels: dict[str, str]
    line: str
    timestamp: datetime


class LokiCollector:
    """Read-only Loki client that emits evidence items."""

    def __init__(
        self,
        base_url: str = "http://localhost:3100",
        *,
        timeout_s: float = 5.0,
        client: httpx.Client | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = float(timeout_s)
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=self.timeout_s)
        self.errors: list[str] = []

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "LokiCollector":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, str]) -> dict:
        try:
            response = self._client.get(f"{self.base_url}{path}", params=params)
        except httpx.HTTPError as exc:
            raise TelemetryUnavailable(f"loki request failed: {exc}") from exc
        if response.status_code >= 400:
            raise TelemetryError(f"loki HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise TelemetryError("loki returned non-JSON payload") from exc
        if payload.get("status") != "success":
            error = payload.get("error") or "unknown error"
            raise TelemetryError(f"loki query error: {error}")
        return payload

    def query_range(
        self,
        query: str,
        *,
        end: datetime | None = None,
        lookback_s: int = 300,
        limit: int = 200,
        direction: str = "backward",
    ) -> list[LogEntry]:
        """Return matching log entries in the lookback window."""
        end_ts = end or utc_now()
        if end_ts.tzinfo is None:
            end_ts = end_ts.replace(tzinfo=timezone.utc)
        start_ts = end_ts - timedelta(seconds=int(lookback_s))
        payload = self._get(
            "/loki/api/v1/query_range",
            {
                "query": query,
                "start": str(int(start_ts.timestamp() * 1e9)),
                "end": str(int(end_ts.timestamp() * 1e9)),
                "limit": str(int(limit)),
                "direction": direction,
            },
        )
        result = (payload.get("data") or {}).get("result") or []
        entries: list[LogEntry] = []
        for stream in result:
            labels = {
                str(k): str(v) for k, v in (stream.get("stream") or {}).items()
            }
            for pair in stream.get("values") or []:
                if not pair or len(pair) < 2:
                    continue
                try:
                    ts_ns = int(pair[0])
                except (TypeError, ValueError):
                    continue
                entries.append(
                    LogEntry(
                        labels=dict(labels),
                        line=str(pair[1]),
                        timestamp=datetime.fromtimestamp(ts_ns / 1e9, tz=timezone.utc),
                    )
                )
        entries.sort(key=lambda entry: entry.timestamp)
        return entries

    def _count(self, query: str, end: datetime, lookback_s: int) -> list[LogEntry]:
        return self.query_range(query, end=end, lookback_s=lookback_s)

    def collect(
        self,
        queries: Iterable[LogSignalQuery],
        *,
        now: datetime | None = None,
        extra_labels: dict[str, str] | None = None,
    ) -> list[EvidenceItem]:
        """
        Run each LogQL query and build one evidence item per query.

        A successful query that matches no lines emits a zero observation
        (``False`` for presence mode, ``0.0`` for count/ratio mode) with
        ``observed_at = now``: an empty log window is itself evidence. A failed
        query emits nothing and is recorded in ``self.errors``.
        """
        received_at = now or utc_now()
        items: list[EvidenceItem] = []
        self.errors = []

        for spec in queries:
            try:
                entries = self._count(spec.query, received_at, spec.ttl_s)
                denominator_entries: list[LogEntry] | None = None
                if spec.denominator is not None:
                    denominator_entries = self._count(
                        spec.denominator, received_at, spec.ttl_s
                    )
            except TelemetryError as exc:
                self.errors.append(f"{spec.signal}: {exc}")
                continue

            observed_at = entries[-1].timestamp if entries else received_at
            if spec.value_mode == "presence":
                value: float | bool = bool(entries)
            elif spec.denominator is not None:
                denominator = max(len(denominator_entries or []), 1)
                value = float(len(entries)) / float(denominator)
            else:
                value = float(len(entries))

            labels: dict[str, str] = {}
            if entries:
                labels.update(entries[-1].labels)
            labels.update(extra_labels or {})
            items.append(
                build_item(
                    source=SOURCE,
                    signal=spec.signal,
                    value=value,
                    observed_at=observed_at,
                    received_at=received_at,
                    provenance=f"logql:{spec.query}",
                    labels=labels,
                    ttl_s=spec.ttl_s,
                )
            )
        return items
