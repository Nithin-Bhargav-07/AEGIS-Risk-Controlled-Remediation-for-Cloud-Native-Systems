"""
Tests for the observation boundary.

The investigation tools must see telemetry, never labels. These tests pin that
contract: labels are stripped on ingestion, tools expose no label parameter, and
an empty store produces an honest "no data" answer instead of fabricated output.
"""
from __future__ import annotations

import asyncio
import inspect

import pytest

from agents.k8s_tools import (
    get_node_metrics,
    get_pod_logs,
    get_recent_events,
    kubectl_describe_pod,
)
from agents.observations import ObservationStore, use_store
from scenarios.crashloop import CrashLoopBackOffScenario
from scenarios.oomkilled import OOMKilledScenario


def _target(store: ObservationStore) -> tuple[str, str]:
    """Return the (pod, namespace) pair the tools would be pointed at."""
    pod = store.pods()[0]
    namespace = next(item.namespace for item in store.observations if item.pod == pod)
    return pod, namespace


def _logs(scenario, cluster: str) -> list[dict]:
    scenario.cluster = cluster
    return asyncio.run(scenario.generate_logs())


@pytest.fixture(scope="module")
def crashloop_logs() -> list[dict]:
    return _logs(CrashLoopBackOffScenario(cluster="customer-api-prod", incident_id="INC-T-1"),
                 "customer-api-prod")


class TestLabelStripping:
    def test_store_drops_label_fields(self, crashloop_logs):
        store = ObservationStore.from_logs(crashloop_logs)
        for item in store.observations:
            assert "incident_type" not in item.payload
            assert "severity" not in item.payload
            assert "incident_id" not in item.payload
            assert "expected_condition" not in item.payload

    def test_store_keeps_observational_fields(self, crashloop_logs):
        store = ObservationStore.from_logs(crashloop_logs)
        messages = " ".join(item.message for item in store.observations)
        assert "DATABASE_URL" in messages  # the real failure evidence survives
        assert store.cluster == "customer-api-prod"
        assert store.pods()


    def test_log_parser_does_not_forward_label(self, crashloop_logs):
        from agents.log_parser import LogParserAgent

        agent = LogParserAgent()
        parsed = agent._rule_parse(crashloop_logs[0])
        assert "incident_type" not in parsed


class TestToolContract:
    @pytest.mark.parametrize(
        "tool", [kubectl_describe_pod, get_pod_logs, get_node_metrics, get_recent_events]
    )
    def test_no_label_parameter(self, tool):
        assert "incident_type" not in inspect.signature(tool.func).parameters

    def test_describe_reports_observed_state(self, crashloop_logs):
        store = ObservationStore.from_logs(crashloop_logs)
        pod, namespace = _target(store)
        with use_store(store):
            output = kubectl_describe_pod.invoke({"pod_name": pod, "namespace": namespace})
        assert pod in output
        assert "CrashLoopBackOff" in output
        assert "Restart Count" in output

    def test_logs_return_real_error_lines(self, crashloop_logs):
        store = ObservationStore.from_logs(crashloop_logs)
        pod, namespace = _target(store)
        with use_store(store):
            output = get_pod_logs.invoke({"pod_name": pod, "namespace": namespace})
        assert "DATABASE_URL" in output

    def test_unknown_pod_is_not_found_not_invented(self, crashloop_logs):
        store = ObservationStore.from_logs(crashloop_logs)
        _, namespace = _target(store)
        with use_store(store):
            output = kubectl_describe_pod.invoke(
                {"pod_name": "does-not-exist", "namespace": namespace}
            )
        # Two pods would be ambiguous; here there is one, so the store resolves it
        # and says so instead of inventing a second pod.
        assert "Resolved:" in output or "NotFound" in output

    def test_no_store_returns_explicit_error(self):
        with use_store(None):
            output = kubectl_describe_pod.invoke({"pod_name": "api", "namespace": "default"})
        assert "no telemetry source" in output.lower()


class TestDeterminism:
    def test_same_store_same_output(self, crashloop_logs):
        store = ObservationStore.from_logs(crashloop_logs)
        pod, namespace = _target(store)
        with use_store(store):
            first = kubectl_describe_pod.invoke({"pod_name": pod, "namespace": namespace})
            second = kubectl_describe_pod.invoke({"pod_name": pod, "namespace": namespace})
        assert first == second

    def test_oom_evidence_drives_state_without_label(self):
        logs = _logs(OOMKilledScenario(cluster="ml-serving-prod", incident_id="INC-T-2"),
                     "ml-serving-prod")
        store = ObservationStore.from_logs(logs)
        pod, namespace = _target(store)
        with use_store(store):
            output = kubectl_describe_pod.invoke({"pod_name": pod, "namespace": namespace})
        assert "OOMKilled" in output or "137" in output
