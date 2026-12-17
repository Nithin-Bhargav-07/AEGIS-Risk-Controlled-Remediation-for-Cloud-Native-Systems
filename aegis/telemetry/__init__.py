"""Telemetry collectors for the AEGIS evidence plane."""
from aegis.telemetry.base import (
    TelemetryError,
    TelemetryUnavailable,
    build_item,
    make_evidence_id,
)
from aegis.telemetry.k8s_events import (
    K8sEventsCollector,
    KubernetesEvent,
)
from aegis.telemetry.loki import LogEntry, LogSignalQuery, LokiCollector
from aegis.telemetry.prometheus import (
    PromSample,
    PrometheusCollector,
    SignalQuery,
)

__all__ = [
    "K8sEventsCollector",
    "KubernetesEvent",
    "LogEntry",
    "LogSignalQuery",
    "LokiCollector",
    "PromSample",
    "PrometheusCollector",
    "SignalQuery",
    "TelemetryError",
    "TelemetryUnavailable",
    "build_item",
    "make_evidence_id",
]
