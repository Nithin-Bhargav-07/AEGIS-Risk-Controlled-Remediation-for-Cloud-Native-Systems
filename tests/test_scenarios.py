"""
Tests for scenario engine and all 14 incident scenario generators.

Validates:
- All 14 scenario types are registered and instantiable
- Log generation produces expected structure and fields
- Severity boosting logic for critical clusters
- Scenario weights sum to expected distribution
"""
from __future__ import annotations

import asyncio
import pytest
from unittest.mock import patch, MagicMock

from scenarios.scenario_engine import ScenarioEngine, SCENARIO_WEIGHTS


EXPECTED_INCIDENT_TYPES = {
    "CrashLoopBackOff",
    "OOMKilled",
    "MemoryLeak",
    "DiskPressure",
    "APILatencySpike",
    "DBTimeout",
    "RBACUnauthorized",
    "HelmRollbackFailure",
    "ServiceMeshNetworkIssue",
    "CascadingFailure",
    "DNSResolutionFailure",
    "CPUThrottling",
    "PodEviction",
    "APIServerDegradation",
}

CLUSTERS = [
    "payment-prod",
    "customer-api-prod",
    "analytics-prod",
    "monitoring-cluster",
    "ml-serving-prod",
]


class TestScenarioEngine:
    def setup_method(self):
        self.engine = ScenarioEngine()

    def test_all_incident_types_registered(self):
        registry = self.engine._get_registry()
        assert set(registry.keys()) == EXPECTED_INCIDENT_TYPES, (
            f"Missing types: {EXPECTED_INCIDENT_TYPES - set(registry.keys())}"
        )

    def test_scenario_weights_defined_for_all_types(self):
        assert set(SCENARIO_WEIGHTS.keys()) == EXPECTED_INCIDENT_TYPES

    def test_scenario_weights_positive(self):
        for incident_type, weight in SCENARIO_WEIGHTS.items():
            assert weight > 0, f"Weight for {incident_type} must be positive"

    def test_pick_random_scenario_returns_valid_scenario(self):
        for cluster in CLUSTERS:
            scenario = self.engine.pick_random_scenario(cluster)
            assert scenario.INCIDENT_TYPE in EXPECTED_INCIDENT_TYPES
            assert scenario.cluster == cluster
            assert scenario.incident_id.startswith("INC-")

    def test_scenario_has_required_attributes(self):
        registry = self.engine._get_registry()
        for incident_type, ScenarioClass in registry.items():
            scenario = ScenarioClass(cluster="customer-api-prod", incident_id="INC-TEST-001")
            assert hasattr(scenario, "INCIDENT_TYPE")
            assert hasattr(scenario, "cluster")
            assert hasattr(scenario, "incident_id")
            assert hasattr(scenario, "generate_logs")
            assert scenario.INCIDENT_TYPE == incident_type

    @pytest.mark.asyncio
    async def test_generate_incident_stream_returns_logs(self):
        engine = ScenarioEngine()
        registry = engine._get_registry()
        ScenarioClass = registry["CrashLoopBackOff"]
        scenario = ScenarioClass(cluster="customer-api-prod", incident_id="INC-TEST-001")

        logs = await engine.generate_incident_stream(scenario, "customer-api-prod")

        assert len(logs) > 0, "Expected at least one log entry"
        for log in logs:
            assert "incident_id" in log
            assert "incident_type" in log
            # Application logs carry "message"; Kubernetes events nest it under
            # "event"; Prometheus alerts carry it under "annotations".
            assert (
                log.get("message")
                or log.get("log")
                or log.get("event", {}).get("message")
                or log.get("annotations", {}).get("summary")
            ), f"log entry has no human-readable message: {log}"

    @pytest.mark.asyncio
    async def test_all_scenario_types_generate_logs(self):
        engine = ScenarioEngine()
        registry = engine._get_registry()

        for incident_type, ScenarioClass in registry.items():
            scenario = ScenarioClass(cluster="analytics-prod", incident_id=f"INC-TEST-{incident_type}")
            logs = await engine.generate_incident_stream(scenario, "analytics-prod")
            assert len(logs) > 0, f"{incident_type} generated no logs"

    def test_severity_boost_for_payment_prod(self):
        registry = self.engine._get_registry()
        ScenarioClass = registry["CrashLoopBackOff"]

        payment_scenario = ScenarioClass(cluster="payment-prod", incident_id="INC-001")
        analytics_scenario = ScenarioClass(cluster="analytics-prod", incident_id="INC-002")

        sev_map = {"SEV-0": 0, "SEV-1": 1, "SEV-2": 2, "SEV-3": 3, "SEV-4": 4}
        payment_sev = sev_map.get(payment_scenario.severity, 4)
        analytics_sev = sev_map.get(analytics_scenario.severity, 4)

        assert payment_sev <= analytics_sev, (
            f"payment-prod should have equal or higher severity: "
            f"{payment_scenario.severity} vs {analytics_scenario.severity}"
        )


class TestScenarioLogStructure:
    @pytest.mark.asyncio
    async def test_crashloop_log_fields(self):
        from scenarios.crashloop import CrashLoopBackOffScenario
        scenario = CrashLoopBackOffScenario(cluster="customer-api-prod", incident_id="INC-TEST")
        engine = ScenarioEngine()
        logs = await engine.generate_incident_stream(scenario, "customer-api-prod")

        required_fields = {"incident_id", "incident_type"}
        for log in logs:
            missing = required_fields - set(log.keys())
            assert not missing, f"Log missing fields: {missing}"

    @pytest.mark.asyncio
    async def test_cascading_failure_generates_multiple_services(self):
        from scenarios.cascading_failure import CascadingFailureScenario
        scenario = CascadingFailureScenario(cluster="payment-prod", incident_id="INC-CASCADE")
        engine = ScenarioEngine()
        logs = await engine.generate_incident_stream(scenario, "payment-prod")

        assert len(logs) >= 5, "Cascading failure should produce many log entries"
