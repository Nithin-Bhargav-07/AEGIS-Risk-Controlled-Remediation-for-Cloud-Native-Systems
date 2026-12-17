"""
Observation store for the investigation tools.

The investigation tools must behave like ``kubectl`` and the metrics API: they
receive a *target* (pod, namespace, node, time window) and return whatever the
cluster recorded. They must never receive the ground-truth incident label.

This module is the boundary that enforces that rule. A scenario produces raw
log/event/metric observations; :meth:`ObservationStore.from_logs` copies only
the observational fields into typed :class:`Observation` records and drops
``incident_type``, ``severity``, and any other label-like metadata. The tools
then read from the active store.

The store is exposed through a :class:`~contextvars.ContextVar`, so a graph run
can install its own snapshot without global mutable state leaking between
concurrent incidents.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

APPLICATION = "application"
K8S_EVENT = "kubernetes_event"
PROMETHEUS_ALERT = "prometheus_alert"

# Fields a tool is allowed to read. Everything else stays inside the scenario
# and is never visible to an agent or a classifier.
_OBSERVATION_FIELDS = {
    "timestamp",
    "log_type",
    "namespace",
    "node",
    "workload",
    "pod",
    "container",
    "level",
    "message",
    "metrics",
    "event",
    "alert_name",
    "alert_severity",
    "annotations",
    "labels",
    "state",
}

_LABEL_FIELDS = {"incident_type", "severity", "incident_id", "expected_condition"}


def _parse_timestamp(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp, normalising to UTC."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Observation:
    """A single observation produced by a telemetry source."""

    observed_at: datetime
    kind: str
    namespace: str
    pod: str | None
    node: str | None
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def message(self) -> str:
        if self.kind == K8S_EVENT:
            return str(self.payload.get("event", {}).get("message", ""))
        if self.kind == PROMETHEUS_ALERT:
            annotations = self.payload.get("annotations", {})
            return str(annotations.get("description") or annotations.get("summary") or "")
        return str(self.payload.get("message", ""))

    @property
    def level(self) -> str:
        return str(self.payload.get("level", "INFO")).upper()

    @property
    def metrics(self) -> dict[str, Any]:
        return dict(self.payload.get("metrics") or {})

    @property
    def reason(self) -> str:
        return str(self.payload.get("event", {}).get("reason", ""))

    @property
    def event_type(self) -> str:
        return str(self.payload.get("event", {}).get("type", ""))

    @property
    def age_seconds(self) -> float:
        return float(self.payload.get("_age_seconds", 0.0))


class ObservationStore:
    """A time-ordered snapshot of observations for one incident."""

    def __init__(self, observations: list[Observation] | None = None, cluster: str | None = None):
        self.observations: list[Observation] = sorted(
            observations or [], key=lambda item: item.observed_at
        )
        self.cluster = cluster
        self._now = (
            max((item.observed_at for item in self.observations), default=None)
            or datetime.now(timezone.utc)
        )

    @property
    def now(self) -> datetime:
        """Reference time for age calculations; the newest observation."""
        return self._now

    def __len__(self) -> int:
        return len(self.observations)

    def __bool__(self) -> bool:
        return bool(self.observations)

    # ── Construction ──────────────────────────────────────────────────────

    @classmethod
    def from_logs(cls, logs: list[dict], cluster: str | None = None) -> "ObservationStore":
        """Build a store from scenario output, dropping every label field."""
        observations: list[Observation] = []

        for entry in logs or []:
            if not isinstance(entry, dict):
                continue
            observed_at = _parse_timestamp(entry.get("timestamp"))
            if observed_at is None:
                continue

            kind = str(entry.get("log_type") or "application")
            namespace = str(entry.get("namespace") or "default")
            event = entry.get("event") or {}
            involved = event.get("involvedObject") or {}

            pod = entry.get("pod")
            if not pod and involved.get("kind") == "Pod":
                pod = involved.get("name")
            if not pod:
                pod = (entry.get("labels") or {}).get("pod")

            payload = {
                key: value
                for key, value in entry.items()
                if key in _OBSERVATION_FIELDS and key not in _LABEL_FIELDS
            }
            observations.append(
                Observation(
                    observed_at=observed_at,
                    kind=kind,
                    namespace=namespace,
                    pod=str(pod) if pod else None,
                    node=entry.get("node"),
                    payload=payload,
                )
            )

        derived_cluster = cluster
        if derived_cluster is None:
            derived_cluster = next(
                (entry.get("cluster") for entry in logs if entry.get("cluster")), None
            )
        return cls(observations, cluster=derived_cluster)

    @classmethod
    def from_state(cls, state: dict) -> "ObservationStore":
        """Build a store from a LangGraph incident state."""
        return cls.from_logs(
            list(state.get("raw_logs") or []),
            cluster=state.get("cluster"),
        )

    # ── Queries ───────────────────────────────────────────────────────────

    def pods(self, namespace: str | None = None) -> list[str]:
        names = {
            item.pod
            for item in self.observations
            if item.pod and (namespace is None or item.namespace == namespace)
        }
        return sorted(names)

    def resolve_pod(self, requested: str, namespace: str | None = None) -> tuple[str | None, str]:
        """
        Map a requested pod name onto an observed pod.

        A real cluster returns "not found" for a wrong name. Scenario data often
        uses one workload per namespace, so we fall back to the single observed
        pod and report the substitution instead of inventing evidence.
        """
        available = self.pods(namespace)
        if requested in available:
            return requested, ""
        if len(available) == 1:
            return available[0], f"(requested {requested!r}; resolved to the only observed pod)"
        return None, ""

    def _window(self, minutes: float) -> datetime:
        return self.now - timedelta(minutes=minutes)

    def application_logs(
        self,
        pod: str | None = None,
        namespace: str | None = None,
        tail: int = 50,
        minutes: float | None = None,
    ) -> list[Observation]:
        lower = self._window(minutes) if minutes else None
        rows = [
            item
            for item in self.observations
            if item.kind == APPLICATION
            and (pod is None or item.pod == pod)
            and (namespace is None or item.namespace == namespace)
            and (lower is None or item.observed_at >= lower)
        ]
        return rows[-tail:] if tail > 0 else rows

    def events(
        self,
        pod: str | None = None,
        namespace: str | None = None,
        minutes: float = 10,
        warnings_only: bool = True,
    ) -> list[Observation]:
        lower = self._window(minutes)
        return [
            item
            for item in self.observations
            if item.kind == K8S_EVENT
            and item.observed_at >= lower
            and (pod is None or item.pod == pod)
            and (namespace is None or item.namespace == namespace)
            and (not warnings_only or item.event_type.lower() == "warning")
        ]

    def alerts(self, namespace: str | None = None, minutes: float = 10) -> list[Observation]:
        lower = self._window(minutes)
        return [
            item
            for item in self.observations
            if item.kind == PROMETHEUS_ALERT
            and item.observed_at >= lower
            and (namespace is None or item.namespace == namespace)
        ]

    def latest_pod_metrics(
        self, pod: str | None = None, namespace: str | None = None
    ) -> dict[str, Any]:
        """Merge the most recent metric samples for a pod."""
        merged: dict[str, Any] = {}
        for item in self.observations:
            if item.kind != APPLICATION or not item.metrics:
                continue
            if pod is not None and item.pod != pod:
                continue
            if namespace is not None and item.namespace != namespace:
                continue
            for key, value in item.metrics.items():
                if value is None:
                    continue
                merged[key] = value
        return merged

    def node_usage(self) -> dict[str, dict[str, float]]:
        """Sum the latest per-pod samples for each node."""
        usage: dict[str, dict[str, float]] = {}
        for item in self.observations:
            if not item.node or not item.metrics:
                continue
            bucket = usage.setdefault(item.node, {"cpu_millicores": 0.0, "memory_mib": 0.0})
            if isinstance(item.metrics.get("cpu_millicores"), (int, float)):
                bucket["cpu_millicores"] += float(item.metrics["cpu_millicores"])
            if isinstance(item.metrics.get("memory_mib"), (int, float)):
                bucket["memory_mib"] += float(item.metrics["memory_mib"])
        return usage

    def format_age(self, observed_at: datetime) -> str:
        seconds = max(0.0, (self.now - observed_at).total_seconds())
        if seconds < 90:
            return f"{int(seconds)}s"
        if seconds < 5400:
            return f"{int(seconds // 60)}m"
        return f"{int(seconds // 3600)}h"


_ACTIVE: ContextVar[ObservationStore | None] = ContextVar("aegis_observation_store", default=None)


def set_active_store(store: ObservationStore | None) -> None:
    """Install the store used by the investigation tools in this context."""
    _ACTIVE.set(store)


def get_active_store() -> ObservationStore | None:
    """Return the store installed for the current context, if any."""
    return _ACTIVE.get()


@contextmanager
def use_store(store: ObservationStore | None) -> Iterator[ObservationStore | None]:
    """Temporarily install a store for the duration of a block."""
    token = _ACTIVE.set(store)
    try:
        yield store
    finally:
        _ACTIVE.reset(token)
