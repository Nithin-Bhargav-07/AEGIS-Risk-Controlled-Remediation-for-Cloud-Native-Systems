"""
Kubernetes Events collector (read-only).

Uses ``kubectl get events -o json`` (or an injected runner for tests) so the
project does not require the Kubernetes Python client. Events are aggregated
into evidence items per ``(reason, involved object)`` with source
``k8s_event``; the item value is the event count and the timestamp is the
event's ``lastTimestamp``.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable

from aegis.evidence.schema import EvidenceItem
from aegis.telemetry.base import (
    TelemetryError,
    TelemetryUnavailable,
    build_item,
    utc_now,
)

SOURCE = "k8s_event"

Runner = Callable[[list[str], float], str]


def _parse_datetime(value: object) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class KubernetesEvent:
    namespace: str
    name: str
    reason: str
    message: str
    type: str
    involved_kind: str
    involved_name: str
    count: int
    first_seen: datetime | None
    last_seen: datetime

    @property
    def is_warning(self) -> bool:
        return self.type.strip().lower() == "warning"

    @classmethod
    def from_api_item(cls, item: dict, *, fallback_time: datetime | None = None) -> "KubernetesEvent":
        metadata = item.get("metadata") or {}
        involved = item.get("involvedObject") or item.get("regarding") or {}
        last_seen = (
            _parse_datetime(item.get("lastTimestamp"))
            or _parse_datetime(item.get("eventTime"))
            or _parse_datetime((item.get("series") or {}).get("lastObservedTime"))
            or _parse_datetime(metadata.get("creationTimestamp"))
            or fallback_time
            or utc_now()
        )
        first_seen = (
            _parse_datetime(item.get("firstTimestamp"))
            or _parse_datetime(item.get("eventTime"))
            or last_seen
        )
        try:
            count = int(item.get("count") or 1)
        except (TypeError, ValueError):
            count = 1
        return cls(
            namespace=str(metadata.get("namespace") or involved.get("namespace") or "default"),
            name=str(metadata.get("name") or ""),
            reason=str(item.get("reason") or "Unknown"),
            message=str(item.get("message") or ""),
            type=str(item.get("type") or "Normal"),
            involved_kind=str(involved.get("kind") or ""),
            involved_name=str(involved.get("name") or ""),
            count=max(count, 1),
            first_seen=first_seen,
            last_seen=last_seen,
        )


def _default_runner(args: list[str], timeout_s: float) -> str:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError as exc:
        raise TelemetryUnavailable("kubectl is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise TelemetryUnavailable("kubectl timed out") from exc
    except OSError as exc:
        raise TelemetryUnavailable(f"kubectl failed to start: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        raise TelemetryError(
            f"kubectl exited {proc.returncode}: {detail[-1] if detail else 'unknown error'}"
        )
    return proc.stdout


class K8sEventsCollector:
    """Read-only collector over the Kubernetes Events API via kubectl."""

    def __init__(
        self,
        *,
        kubectl: str = "kubectl",
        kubeconfig: str | None = None,
        context: str | None = None,
        runner: Runner | None = None,
        timeout_s: float = 10.0,
    ):
        self.kubectl = kubectl
        self.kubeconfig = kubeconfig
        self.context = context
        self._runner = runner or _default_runner
        self.timeout_s = float(timeout_s)
        self.errors: list[str] = []

    def _command(self, namespace: str | None) -> list[str]:
        args = [self.kubectl]
        if self.kubeconfig:
            args += ["--kubeconfig", self.kubeconfig]
        if self.context:
            args += ["--context", self.context]
        args += ["get", "events", "-o", "json"]
        if namespace:
            args += ["-n", namespace]
        else:
            args.append("-A")
        return args

    def list_events(
        self,
        *,
        namespace: str | None = None,
        involved_name: str | None = None,
        now: datetime | None = None,
    ) -> list[KubernetesEvent]:
        """Fetch Kubernetes events as typed records."""
        stdout = self._runner(self._command(namespace), self.timeout_s)
        try:
            payload = json.loads(stdout or "{}")
        except json.JSONDecodeError as exc:
            raise TelemetryError("kubectl returned invalid JSON for events") from exc
        fallback = now or utc_now()
        events = [
            KubernetesEvent.from_api_item(item, fallback_time=fallback)
            for item in payload.get("items") or []
            if isinstance(item, dict)
        ]
        if involved_name:
            events = [event for event in events if event.involved_name == involved_name]
        return events

    def collect(
        self,
        events: Iterable[KubernetesEvent] | None = None,
        *,
        namespace: str | None = None,
        involved_name: str | None = None,
        now: datetime | None = None,
        extra_labels: dict[str, str] | None = None,
        warnings_only: bool = False,
    ) -> list[EvidenceItem]:
        """
        Aggregate events into one evidence item per (reason, involved object).

        The signal name is ``k8s_event_<reason>`` (lowercased, snake-cased).
        Values are integer counts, so repeated observations of the same reason
        are consistent. If `kubectl` fails, the error is recorded in
        ``self.errors`` and an empty list is returned.
        """
        received_at = now or utc_now()
        self.errors = []
        if events is None:
            try:
                events = self.list_events(
                    namespace=namespace, involved_name=involved_name, now=received_at
                )
            except TelemetryError as exc:
                self.errors.append(str(exc))
                return []

        grouped: dict[tuple[str, str], dict] = {}
        for event in events:
            if warnings_only and not event.is_warning:
                continue
            key = (event.reason, event.involved_name or event.name)
            bucket = grouped.setdefault(
                key,
                {
                    "count": 0,
                    "last_seen": event.last_seen,
                    "namespace": event.namespace,
                    "kind": event.involved_kind,
                    "name": event.involved_name or event.name,
                    "type": event.type,
                },
            )
            bucket["count"] += event.count
            if event.last_seen > bucket["last_seen"]:
                bucket["last_seen"] = event.last_seen

        items: list[EvidenceItem] = []
        for (reason, _key_name), bucket in sorted(grouped.items()):
            signal = "k8s_event_" + _snake(reason)
            labels = {
                "namespace": bucket["namespace"],
                "kind": bucket["kind"],
                "involved_object": bucket["name"],
                "reason": reason,
                "type": bucket["type"],
            }
            labels.update(extra_labels or {})
            items.append(
                build_item(
                    source=SOURCE,
                    signal=signal,
                    value=float(bucket["count"]),
                    observed_at=bucket["last_seen"],
                    received_at=received_at,
                    provenance=f"k8s:events/{bucket['namespace']}",
                    labels=labels,
                    ttl_s=180,
                )
            )
        return items


def _snake(text: str) -> str:
    out: list[str] = []
    for index, char in enumerate(text.strip()):
        if char.isupper() and index > 0 and not text[index - 1].isupper():
            out.append("_")
        if char.isalnum():
            out.append(char.lower())
        elif not out or out[-1] != "_":
            out.append("_")
    return "".join(out).strip("_") or "unknown"
