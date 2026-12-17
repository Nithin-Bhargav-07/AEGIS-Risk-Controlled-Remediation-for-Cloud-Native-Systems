"""
Prometheus evidence collector.

Runs PromQL instant/range queries over the HTTP API and converts every series
into an :class:`~aegis.evidence.schema.EvidenceItem` with source
``prometheus``, the query as provenance, and the series labels as labels.

The collector is transport-injectable (``httpx.Client``) so tests never touch
the network: pass a client built on ``httpx.MockTransport``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

import httpx

from aegis.evidence.schema import EvidenceItem
from aegis.telemetry.base import (
    TelemetryError,
    TelemetryUnavailable,
    build_item,
    utc_now,
)

SOURCE = "prometheus"


@dataclass(frozen=True)
class SignalQuery:
    """A PromQL query that produces one canonical evidence signal."""

    signal: str
    expr: str
    ttl_s: int = 120


@dataclass(frozen=True)
class PromSample:
    """One value returned by a Prometheus instant query."""

    labels: dict[str, str]
    value: float
    observed_at: datetime


class PrometheusCollector:
    """Read-only Prometheus client that emits evidence items."""

    def __init__(
        self,
        base_url: str = "http://localhost:9090",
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

    def __enter__(self) -> "PrometheusCollector":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ── HTTP ───────────────────────────────────────────────────────────

    def _get(self, path: str, params: dict[str, str]) -> dict:
        try:
            response = self._client.get(f"{self.base_url}{path}", params=params)
        except httpx.HTTPError as exc:
            raise TelemetryUnavailable(f"prometheus request failed: {exc}") from exc
        if response.status_code >= 400:
            raise TelemetryError(f"prometheus HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise TelemetryError("prometheus returned non-JSON payload") from exc
        if payload.get("status") != "success":
            error = payload.get("error") or "unknown error"
            raise TelemetryError(f"prometheus query error: {error}")
        return payload

    @staticmethod
    def _parse_samples(result: Iterable[dict]) -> list[PromSample]:
        samples: list[PromSample] = []
        for series in result or []:
            pair = series.get("value")
            if not pair or len(pair) < 2:
                continue
            raw_ts, raw_value = pair[0], pair[1]
            try:
                value = float(raw_value)
                observed_at = datetime.fromtimestamp(float(raw_ts), tz=timezone.utc)
            except (TypeError, ValueError):
                continue
            # NaN/Inf are not usable observations; treating them as evidence
            # would poison freshness/consistency scoring.
            if math.isnan(value) or math.isinf(value):
                continue
            labels = {str(k): str(v) for k, v in (series.get("metric") or {}).items()}
            samples.append(PromSample(labels=labels, value=value, observed_at=observed_at))
        return samples

    def query_instant(self, expr: str) -> list[PromSample]:
        """Evaluate a PromQL expression at ``now``."""
        payload = self._get("/api/v1/query", {"query": expr})
        result = (payload.get("data") or {}).get("result") or []
        return self._parse_samples(result)

    def query_range(
        self, expr: str, start: datetime, end: datetime, step: str = "60s"
    ) -> list[PromSample]:
        """Evaluate a PromQL range query; returns every point as a sample."""
        payload = self._get(
            "/api/v1/query_range",
            {
                "query": expr,
                "start": str(start.timestamp()),
                "end": str(end.timestamp()),
                "step": step,
            },
        )
        result = (payload.get("data") or {}).get("result") or []
        samples: list[PromSample] = []
        for series in result:
            labels = {str(k): str(v) for k, v in (series.get("metric") or {}).items()}
            for pair in series.get("values") or []:
                if not pair or len(pair) < 2:
                    continue
                try:
                    value = float(pair[1])
                    observed_at = datetime.fromtimestamp(float(pair[0]), tz=timezone.utc)
                except (TypeError, ValueError):
                    continue
                if math.isnan(value) or math.isinf(value):
                    continue
                samples.append(
                    PromSample(labels=dict(labels), value=value, observed_at=observed_at)
                )
        return samples

    # ── Evidence ───────────────────────────────────────────────────────

    def collect(
        self,
        queries: Iterable[SignalQuery],
        *,
        now: datetime | None = None,
        extra_labels: dict[str, str] | None = None,
    ) -> list[EvidenceItem]:
        """
        Run each signal query and convert results into evidence items.

        A failing query is recorded in ``self.errors`` and skipped; the other
        queries still produce evidence.
        """
        received_at = now or utc_now()
        items: list[EvidenceItem] = []
        self.errors = []
        for query in queries:
            try:
                samples = self.query_instant(query.expr)
            except TelemetryError as exc:
                self.errors.append(f"{query.signal}: {exc}")
                continue
            for sample in samples:
                labels = dict(sample.labels)
                labels.update(extra_labels or {})
                items.append(
                    build_item(
                        source=SOURCE,
                        signal=query.signal,
                        value=sample.value,
                        observed_at=sample.observed_at,
                        received_at=received_at,
                        provenance=f"promql:{query.expr}",
                        labels=labels,
                        ttl_s=query.ttl_s,
                    )
                )
        return items
