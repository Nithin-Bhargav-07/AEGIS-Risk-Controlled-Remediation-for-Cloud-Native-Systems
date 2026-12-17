"""
Evidence collectors and the unified evidence plane.

Two entry points:

* :func:`evidence_from_observations` converts an
  :class:`~agents.observations.ObservationStore` (the label-free snapshot used
  by the investigation tools) into an :class:`EvidenceSet`. Application logs,
  Kubernetes events, Prometheus alerts, and metric samples become typed
  observations with source, provenance, timestamps, and TTL. Derived
  ``service_degraded`` booleans are emitted once per independent source so
  cross-source corroboration has something real to measure.
* :class:`EvidencePlane` collects live evidence from Prometheus, Loki, and the
  Kubernetes Events API into one :class:`EvidenceSet` for the OACG gate.

Neither entry point scores evidence; that is :mod:`aegis.evidence.quality`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from aegis.evidence.schema import EvidenceItem, EvidenceSet, to_utc, utc_now
from aegis.telemetry.base import build_item
from aegis.telemetry.k8s_events import K8sEventsCollector
from aegis.telemetry.loki import LogSignalQuery, LokiCollector
from aegis.telemetry.prometheus import PrometheusCollector, SignalQuery

# Generic triage panel: the minimum evidence the orchestrator expects before
# it allows remediation. Every expected signal must be corroborated by at least
# two independent sources for the gate to pass.
DEFAULT_TRIAGE_SIGNALS: frozenset[str] = frozenset({"service_degraded"})

# SLO panel used by the live evidence plane. Prometheus reports metrics and
# Loki reports the same error-rate signal as a log-line ratio, so the two
# sources can corroborate each other.
DEFAULT_SLO_SIGNALS: frozenset[str] = frozenset(
    {
        "service_degraded",
        "error_rate",
        "cpu_utilization",
        "memory_utilization",
        "p99_latency_ms",
    }
)

_TTL_LOGS = 300
_TTL_EVENTS = 180
_TTL_METRICS = 600


def _snake(text: str) -> str:
    out: list[str] = []
    for index, char in enumerate(str(text).strip()):
        if char.isupper() and index > 0 and not str(text)[index - 1].isupper():
            out.append("_")
        if char.isalnum():
            out.append(char.lower())
        elif not out or out[-1] != "_":
            out.append("_")
    return "".join(out).strip("_") or "unknown"


# ─────────────────────────────────────────────────────────────────────────────
# ObservationStore -> EvidenceSet
# ─────────────────────────────────────────────────────────────────────────────


def evidence_from_observations(
    store: Any,
    *,
    now: datetime | None = None,
    expected_signals: Iterable[str] | None = None,
    cluster: str | None = None,
) -> EvidenceSet:
    """
    Build an :class:`EvidenceSet` from an ``ObservationStore``.

    Source mapping:

    * ``loki`` — application log levels and error ratio.
    * ``k8s_event`` — Kubernetes warning events.
    * ``prometheus`` — firing alerts and metric samples.

    The derived ``service_degraded`` signal is emitted independently by each
    source that has observations, which is what makes corroboration and
    consistency meaningful. A source that has no observations emits nothing;
    that shows up as a missing signal rather than as fabricated agreement.
    """
    received_at = to_utc(now or getattr(store, "now", None) or utc_now())
    cluster_name = cluster or getattr(store, "cluster", None)
    observations = list(getattr(store, "observations", []) or [])
    items: list[EvidenceItem] = []

    def labels_for(**extra: Any) -> dict[str, str]:
        labels = {k: str(v) for k, v in extra.items() if v not in (None, "")}
        if cluster_name:
            labels["cluster"] = str(cluster_name)
        return labels

    # ── Application logs (source: loki) ────────────────────────────────
    app_logs = [
        obs for obs in observations if getattr(obs, "kind", "") == "application"
    ]
    if app_logs:
        newest = max(obs.observed_at for obs in app_logs)
        errors = sum(
            1 for obs in app_logs
            if obs.level in {"ERROR", "CRITICAL", "FATAL"}
        )
        error_rate = float(errors) / float(len(app_logs))
        pod = app_logs[-1].pod
        namespace = app_logs[-1].namespace
        log_labels = labels_for(namespace=namespace, pod=pod)
        items.append(
            build_item(
                source="loki",
                signal="service_degraded",
                value=bool(errors > 0),
                observed_at=newest,
                received_at=received_at,
                provenance="observations://application_logs/degradation",
                labels=log_labels,
                ttl_s=_TTL_LOGS,
            )
        )
        items.append(
            build_item(
                source="loki",
                signal="log_error_rate",
                value=error_rate,
                observed_at=newest,
                received_at=received_at,
                provenance="observations://application_logs/error_ratio",
                labels=log_labels,
                ttl_s=_TTL_LOGS,
            )
        )

    # ── Kubernetes events (source: k8s_event) ──────────────────────────
    event_obs = [
        obs for obs in observations if getattr(obs, "kind", "") == "kubernetes_event"
    ]
    if event_obs:
        newest = max(obs.observed_at for obs in event_obs)
        warnings = [obs for obs in event_obs if obs.event_type.lower() == "warning"]
        warning_count = sum(
            _safe_int((obs.payload.get("event") or {}).get("count"), default=1)
            for obs in warnings
        )
        first = event_obs[-1]
        event_labels = labels_for(namespace=first.namespace, pod=first.pod)
        items.append(
            build_item(
                source="k8s_event",
                signal="service_degraded",
                value=bool(warnings),
                observed_at=newest,
                received_at=received_at,
                provenance="observations://k8s_events/degradation",
                labels=event_labels,
                ttl_s=_TTL_EVENTS,
            )
        )
        items.append(
            build_item(
                source="k8s_event",
                signal="k8s_warning_count",
                value=float(warning_count),
                observed_at=newest,
                received_at=received_at,
                provenance="observations://k8s_events/warning_count",
                labels=event_labels,
                ttl_s=_TTL_EVENTS,
            )
        )

    # ── Prometheus alerts + metrics (source: prometheus) ───────────────
    alert_obs = [
        obs for obs in observations if getattr(obs, "kind", "") == "prometheus_alert"
    ]
    if alert_obs:
        newest = max(obs.observed_at for obs in alert_obs)
        first = alert_obs[-1]
        alert_labels = labels_for(namespace=first.namespace)
        items.append(
            build_item(
                source="prometheus",
                signal="service_degraded",
                value=True,
                observed_at=newest,
                received_at=received_at,
                provenance="observations://prometheus_alerts/degradation",
                labels=alert_labels,
                ttl_s=_TTL_LOGS,
            )
        )
        items.append(
            build_item(
                source="prometheus",
                signal="alert_count",
                value=float(len(alert_obs)),
                observed_at=newest,
                received_at=received_at,
                provenance="observations://prometheus_alerts/count",
                labels=alert_labels,
                ttl_s=_TTL_LOGS,
            )
        )

    metric_obs = [
        obs
        for obs in observations
        if isinstance(getattr(obs, "payload", {}).get("metrics"), dict)
        and obs.payload.get("metrics")
    ]
    if metric_obs:
        newest_obs = max(metric_obs, key=lambda obs: obs.observed_at)
        metrics = newest_obs.payload.get("metrics") or {}
        metric_labels = labels_for(
            namespace=newest_obs.namespace,
            pod=newest_obs.pod,
            node=newest_obs.node,
        )
        for key, value in metrics.items():
            if isinstance(value, bool):
                numeric: float | None = 1.0 if value else 0.0
            elif isinstance(value, (int, float)):
                numeric = float(value)
            else:
                continue
            items.append(
                build_item(
                    source="prometheus",
                    signal=f"metric_{_snake(key)}",
                    value=numeric,
                    observed_at=newest_obs.observed_at,
                    received_at=received_at,
                    provenance=f"observations://metrics/{key}",
                    labels=metric_labels,
                    ttl_s=_TTL_METRICS,
                )
            )

    expected = set(
        expected_signals
        if expected_signals is not None
        else DEFAULT_TRIAGE_SIGNALS
    )
    return EvidenceSet(items=items, expected_signals=expected, now=received_at)


def _safe_int(value: Any, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def evidence_from_dicts(
    rows: Iterable[dict[str, Any]] | Iterable[EvidenceItem],
    *,
    expected_signals: Iterable[str],
    now: datetime | None = None,
) -> EvidenceSet:
    """Parse serialized evidence items (e.g. from an incident bundle)."""
    items: list[EvidenceItem] = []
    for row in rows:
        items.append(row if isinstance(row, EvidenceItem) else EvidenceItem.from_dict(row))
    ref_now = to_utc(now) if now is not None else (max((i.observed_at for i in items), default=utc_now()))
    return EvidenceSet(items=items, expected_signals=set(expected_signals), now=ref_now)


# ─────────────────────────────────────────────────────────────────────────────
# Live evidence plane
# ─────────────────────────────────────────────────────────────────────────────


def default_prometheus_queries(
    namespace: str = "default", pod_regex: str = ".*"
) -> list[SignalQuery]:
    """SLO metric queries for an Online Boutique style service."""
    selector = f'namespace="{namespace}",pod=~"{pod_regex}"'
    return [
        SignalQuery(
            signal="cpu_utilization",
            expr=(
                f'sum(rate(container_cpu_usage_seconds_total{{{selector},container!=""}}[1m]))'
                f' / clamp_min(sum(kube_pod_container_resource_limits{{{selector},resource="cpu"}}), 0.001)'
            ),
            ttl_s=_TTL_METRICS,
        ),
        SignalQuery(
            signal="memory_utilization",
            expr=(
                f'sum(container_memory_working_set_bytes{{{selector},container!=""}})'
                f' / clamp_min(sum(kube_pod_container_resource_limits{{{selector},resource="memory"}}), 1)'
            ),
            ttl_s=_TTL_METRICS,
        ),
        SignalQuery(
            signal="error_rate",
            expr=(
                f'sum(rate(http_requests_total{{{selector},status=~"5.."}}[1m]))'
                f' / clamp_min(sum(rate(http_requests_total{{{selector}}}[1m])), 0.001)'
            ),
            ttl_s=_TTL_METRICS,
        ),
        SignalQuery(
            signal="p99_latency_ms",
            expr=(
                f'histogram_quantile(0.99, sum(rate(http_request_duration_seconds_bucket{{{selector}}}[1m])) by (le)) * 1000'
            ),
            ttl_s=_TTL_METRICS,
        ),
        SignalQuery(
            signal="service_degraded",
            expr=f'max(ALERTS{{namespace="{namespace}",alertstate="firing"}})',
            ttl_s=_TTL_LOGS,
        ),
    ]


def default_loki_queries(
    namespace: str = "default", pod_regex: str = ".*"
) -> list[LogSignalQuery]:
    """Log queries mirroring the SLO panel (error rate as a log ratio)."""
    selector = f'{{namespace="{namespace}",pod=~"{pod_regex}"}}'
    return [
        LogSignalQuery(
            signal="error_rate",
            query=f'{selector} |~ "(?i)error|exception|panic|timeout"',
            denominator=selector,
            ttl_s=_TTL_LOGS,
        ),
        LogSignalQuery(
            signal="service_degraded",
            query=f'{selector} |~ "(?i)error|exception|panic|timeout"',
            ttl_s=_TTL_LOGS,
            value_mode="presence",
        ),
    ]


@dataclass
class EvidencePlane:
    """
    Collects one evidence snapshot from live telemetry sources.

    Any collector may be ``None`` (for example in CI); missing collectors simply
    contribute no items, and the quality gate reports the resulting gaps.
    """

    prometheus: PrometheusCollector | None = None
    loki: LokiCollector | None = None
    k8s_events: K8sEventsCollector | None = None
    expected_signals: frozenset[str] = DEFAULT_SLO_SIGNALS

    def snapshot(
        self,
        *,
        namespace: str = "default",
        pod_regex: str = ".*",
        involved_name: str | None = None,
        now: datetime | None = None,
        expected_signals: Iterable[str] | None = None,
    ) -> EvidenceSet:
        received_at = to_utc(now or utc_now())
        items: list[EvidenceItem] = []
        extra_labels = {"namespace": namespace, "pod": pod_regex}

        if self.prometheus is not None:
            items.extend(
                self.prometheus.collect(
                    default_prometheus_queries(namespace, pod_regex),
                    now=received_at,
                    extra_labels={"namespace": namespace},
                )
            )
        if self.loki is not None:
            items.extend(
                self.loki.collect(
                    default_loki_queries(namespace, pod_regex),
                    now=received_at,
                    extra_labels={"namespace": namespace},
                )
            )
        if self.k8s_events is not None:
            items.extend(
                self.k8s_events.collect(
                    namespace=namespace,
                    involved_name=involved_name,
                    now=received_at,
                    extra_labels={"namespace": namespace},
                )
            )

        # Kubernetes events do not carry a service_degraded signal by default;
        # derive one from warning events so the event source can corroborate.
        event_items = [item for item in items if item.source == "k8s_event"]
        if event_items:
            warnings = [
                item for item in event_items
                if item.labels.get("type", "").lower() == "warning"
            ]
            newest = max(item.observed_at for item in event_items)
            items.append(
                build_item(
                    source="k8s_event",
                    signal="service_degraded",
                    value=bool(warnings),
                    observed_at=newest,
                    received_at=received_at,
                    provenance="k8s:events/degradation",
                    labels={"namespace": namespace, "pod": pod_regex},
                    ttl_s=_TTL_EVENTS,
                )
            )

        expected = set(expected_signals if expected_signals is not None else self.expected_signals)
        return EvidenceSet(items=items, expected_signals=expected, now=received_at)

    def errors(self) -> dict[str, list[str]]:
        return {
            "prometheus": list(self.prometheus.errors) if self.prometheus else [],
            "loki": list(self.loki.errors) if self.loki else [],
            "k8s_events": list(self.k8s_events.errors) if self.k8s_events else [],
        }
