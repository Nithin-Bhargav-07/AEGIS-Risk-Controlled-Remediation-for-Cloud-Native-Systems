"""Tests for the telemetry collectors (Prometheus, Loki, Kubernetes events)."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from aegis.evidence.schema import EvidenceItem
from aegis.telemetry.k8s_events import K8sEventsCollector, KubernetesEvent, _snake
from aegis.telemetry.loki import LogSignalQuery, LokiCollector
from aegis.telemetry.prometheus import PrometheusCollector, SignalQuery

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def _prom_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class TestPrometheusCollector:
    def test_instant_query_parses_samples_and_skips_nan(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/v1/query"
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "resultType": "vector",
                        "result": [
                            {
                                "metric": {"pod": "api-1", "namespace": "prod"},
                                "value": [1767268800.0, "0.42"],
                            },
                            {
                                "metric": {"pod": "api-2"},
                                "value": [1767268800.0, "NaN"],
                            },
                            {
                                "metric": {"pod": "api-3"},
                                "value": [1767268800.0, "+Inf"],
                            },
                        ],
                    },
                },
            )

        with _prom_client(handler) as client:
            collector = PrometheusCollector("http://prom.test", client=client)
            samples = collector.query_instant('up{pod="api-1"}')

        assert len(samples) == 1
        assert samples[0].value == pytest.approx(0.42)
        assert samples[0].labels == {"pod": "api-1", "namespace": "prod"}
        assert samples[0].observed_at.tzinfo is not None

    def test_query_range_returns_all_points(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api/v1/query_range"
            assert request.url.params["step"] == "30s"
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {
                                "metric": {"pod": "api-1"},
                                "values": [
                                    [1767268740.0, "100"],
                                    [1767268770.0, "120"],
                                ],
                            }
                        ]
                    },
                },
            )

        with _prom_client(handler) as client:
            collector = PrometheusCollector("http://prom.test", client=client)
            samples = collector.query_range("metric", NOW, NOW, step="30s")

        assert [s.value for s in samples] == [100.0, 120.0]

    def test_collect_builds_evidence_and_records_failed_queries(self):
        def handler(request: httpx.Request) -> httpx.Response:
            expr = request.url.params.get("query", "")
            if "broken" in expr:
                return httpx.Response(500, text="boom")
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {
                                "metric": {"pod": "api-1"},
                                "value": [NOW.timestamp(), "0.5"],
                            }
                        ]
                    },
                },
            )

        queries = [
            SignalQuery(signal="cpu_utilization", expr='rate(container_cpu{pod="api-1"}[1m])', ttl_s=90),
            SignalQuery(signal="memory_utilization", expr="broken_query", ttl_s=90),
        ]
        with _prom_client(handler) as client:
            collector = PrometheusCollector("http://prom.test", client=client)
            items = collector.collect(queries, now=NOW, extra_labels={"cluster": "prod"})

        assert len(items) == 1
        item = items[0]
        assert isinstance(item, EvidenceItem)
        assert item.source == "prometheus"
        assert item.signal == "cpu_utilization"
        assert item.value == pytest.approx(0.5)
        assert item.ttl_s == 90
        assert item.provenance.startswith("promql:")
        assert item.labels["pod"] == "api-1"
        assert item.labels["cluster"] == "prod"
        assert collector.errors and "memory_utilization" in collector.errors[0]

    def test_http_error_does_not_raise_from_collect(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with _prom_client(handler) as client:
            collector = PrometheusCollector("http://prom.test", client=client)
            items = collector.collect(
                [SignalQuery(signal="cpu_utilization", expr="up")], now=NOW
            )
        assert items == []
        assert collector.errors

    def test_evidence_ids_are_stable_and_deterministic(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {"metric": {"pod": "api-1"}, "value": [NOW.timestamp(), "1"]}
                        ]
                    },
                },
            )

        query = [SignalQuery(signal="cpu_utilization", expr="up")]
        with _prom_client(handler) as client:
            collector = PrometheusCollector("http://prom.test", client=client)
            first = collector.collect(query, now=NOW)
            second = collector.collect(query, now=NOW)
        assert first[0].evidence_id == second[0].evidence_id


class TestLokiCollector:
    def test_query_range_parses_streams_sorted_by_time(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/loki/api/v1/query_range"
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "result": [
                            {
                                "stream": {"pod": "api-1"},
                                "values": [
                                    [str(int(NOW.timestamp() * 1e9)), "second"],
                                    [str(int((NOW.timestamp() - 5) * 1e9)), "first"],
                                ],
                            }
                        ]
                    },
                },
            )

        with _prom_client(handler) as client:
            collector = LokiCollector("http://loki.test", client=client)
            entries = collector.query_range('{pod="api-1"}', end=NOW)

        assert [e.line for e in entries] == ["first", "second"]
        assert entries[0].labels == {"pod": "api-1"}

    def test_collect_count_ratio_and_presence(self):
        def handler(request: httpx.Request) -> httpx.Response:
            query = request.url.params.get("query", "")
            lines = []
            if "numerator" in query:
                lines = [[str(int(NOW.timestamp() * 1e9)), "error line"]] * 2
            elif "denominator" in query:
                lines = [[str(int(NOW.timestamp() * 1e9)), "line"]] * 10
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {"result": [{"stream": {"pod": "api-1"}, "values": lines}]},
                },
            )

        queries = [
            LogSignalQuery(signal="error_rate", query="numerator", denominator="denominator"),
            LogSignalQuery(signal="error_count", query="numerator"),
            LogSignalQuery(signal="service_degraded", query="numerator", value_mode="presence"),
            LogSignalQuery(signal="service_degraded", query="no_match", value_mode="presence"),
        ]
        with _prom_client(handler) as client:
            collector = LokiCollector("http://loki.test", client=client)
            items = collector.collect(queries, now=NOW)

        assert len(items) == 4
        error_rate, error_count, present, absent = items
        assert error_rate.source == "loki"
        assert error_rate.value == pytest.approx(0.2)
        assert error_rate.provenance.startswith("logql:")
        assert error_count.value == pytest.approx(2.0)
        assert present.value is True
        assert absent.value is False
        assert absent.observed_at == NOW

    def test_failed_log_query_is_recorded_and_skipped(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, text="bad gateway")

        with _prom_client(handler) as client:
            collector = LokiCollector("http://loki.test", client=client)
            items = collector.collect(
                [LogSignalQuery(signal="error_rate", query="{pod=\"x\"}")], now=NOW
            )
        assert items == []
        assert collector.errors


class TestK8sEventsCollector:
    def test_list_events_parses_kubectl_json(self):
        payload = {
            "items": [
                {
                    "metadata": {"name": "ev-1", "namespace": "analytics"},
                    "involvedObject": {
                        "kind": "Pod",
                        "name": "api-1",
                        "namespace": "analytics",
                    },
                    "reason": "BackOff",
                    "message": "Back-off restarting failed container",
                    "type": "Warning",
                    "count": 3,
                    "firstTimestamp": "2026-01-01T11:55:00Z",
                    "lastTimestamp": "2026-01-01T11:59:00Z",
                },
                {
                    "metadata": {"name": "ev-2", "namespace": "default"},
                    "involvedObject": {"kind": "Pod", "name": "other"},
                    "reason": "Started",
                    "message": "Started container",
                    "type": "Normal",
                    "count": 1,
                    "lastTimestamp": "2026-01-01T11:58:00Z",
                },
            ]
        }

        def runner(args, timeout_s):
            assert "get" in args and "events" in args and "-A" in args
            return __import__("json").dumps(payload)

        collector = K8sEventsCollector(runner=runner)
        events = collector.list_events()
        assert len(events) == 2
        first = events[0]
        assert first.namespace == "analytics"
        assert first.involved_kind == "Pod"
        assert first.involved_name == "api-1"
        assert first.reason == "BackOff"
        assert first.count == 3
        assert first.is_warning is True
        assert first.last_seen == datetime(2026, 1, 1, 11, 59, tzinfo=timezone.utc)

        filtered = collector.list_events(involved_name="other")
        assert [e.name for e in filtered] == ["ev-2"]

    def test_collect_aggregates_counts_and_signals(self):
        events = [
            KubernetesEvent(
                namespace="analytics", name="e1", reason="BackOff", message="",
                type="Warning", involved_kind="Pod", involved_name="api-1",
                count=2, first_seen=NOW, last_seen=NOW,
            ),
            KubernetesEvent(
                namespace="analytics", name="e2", reason="BackOff", message="",
                type="Warning", involved_kind="Pod", involved_name="api-1",
                count=3, first_seen=NOW, last_seen=NOW,
            ),
            KubernetesEvent(
                namespace="analytics", name="e3", reason="Started", message="",
                type="Normal", involved_kind="Pod", involved_name="api-1",
                count=1, first_seen=NOW, last_seen=NOW,
            ),
        ]
        collector = K8sEventsCollector(runner=lambda *_: "{}")
        items = collector.collect(events, now=NOW, extra_labels={"cluster": "prod"})

        by_signal = {item.signal: item for item in items}
        assert set(by_signal) == {"k8s_event_back_off", "k8s_event_started"}
        assert by_signal["k8s_event_back_off"].source == "k8s_event"
        assert by_signal["k8s_event_back_off"].value == pytest.approx(5.0)
        assert by_signal["k8s_event_back_off"].labels["reason"] == "BackOff"
        assert by_signal["k8s_event_back_off"].labels["involved_object"] == "api-1"
        assert by_signal["k8s_event_back_off"].labels["cluster"] == "prod"

        warnings = collector.collect(events, now=NOW, warnings_only=True)
        assert {item.signal for item in warnings} == {"k8s_event_back_off"}

    def test_missing_kubectl_is_recorded_not_raised(self):
        from aegis.telemetry.base import TelemetryUnavailable

        def runner(args, timeout_s):
            raise TelemetryUnavailable("kubectl is not installed")

        collector = K8sEventsCollector(runner=runner)
        items = collector.collect(now=NOW)
        assert items == []
        assert collector.errors and "kubectl" in collector.errors[0]

    def test_snake_case(self):
        assert _snake("BackOff") == "back_off"
        assert _snake("FailedScheduling") == "failed_scheduling"
        assert _snake("Evicted") == "evicted"
        assert _snake("") == "unknown"
