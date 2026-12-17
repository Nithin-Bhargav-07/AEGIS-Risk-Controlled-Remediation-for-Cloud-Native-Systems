"""
Scenario Engine — selects, initializes, and streams incident scenarios.
Each scenario generates a realistic time-ordered stream of logs with
cascading failure patterns, noise interleaving, and multi-signal correlation.
"""
from __future__ import annotations

import random
import uuid
from typing import Any


SCENARIO_WEIGHTS: dict[str, int] = {
    "CrashLoopBackOff": 15,
    "OOMKilled": 12,
    "MemoryLeak": 10,
    "DiskPressure": 8,
    "APILatencySpike": 12,
    "DBTimeout": 10,
    "RBACUnauthorized": 5,
    "HelmRollbackFailure": 5,
    "ServiceMeshNetworkIssue": 8,
    "CascadingFailure": 4,
    "DNSResolutionFailure": 7,
    "CPUThrottling": 10,
    "PodEviction": 9,
    "APIServerDegradation": 3,
}


class ScenarioEngine:
    """Manages incident scenario lifecycle and log stream generation."""

    def _get_registry(self) -> dict[str, type]:
        from scenarios.crashloop import CrashLoopBackOffScenario
        from scenarios.oomkilled import OOMKilledScenario
        from scenarios.memory_leak import MemoryLeakScenario
        from scenarios.disk_pressure import DiskPressureScenario
        from scenarios.api_latency import APILatencySpikeScenario
        from scenarios.db_timeout import DBTimeoutScenario
        from scenarios.rbac_unauthorized import RBACUnauthorizedScenario
        from scenarios.helm_rollback import HelmRollbackFailureScenario
        from scenarios.service_mesh import ServiceMeshScenario
        from scenarios.cascading_failure import CascadingFailureScenario
        from scenarios.dns_failure import DNSResolutionFailureScenario
        from scenarios.cpu_throttling import CPUThrottlingScenario
        from scenarios.pod_eviction import PodEvictionScenario
        from scenarios.api_server_degradation import APIServerDegradationScenario

        return {
            "CrashLoopBackOff": CrashLoopBackOffScenario,
            "OOMKilled": OOMKilledScenario,
            "MemoryLeak": MemoryLeakScenario,
            "DiskPressure": DiskPressureScenario,
            "APILatencySpike": APILatencySpikeScenario,
            "DBTimeout": DBTimeoutScenario,
            "RBACUnauthorized": RBACUnauthorizedScenario,
            "HelmRollbackFailure": HelmRollbackFailureScenario,
            "ServiceMeshNetworkIssue": ServiceMeshScenario,
            "CascadingFailure": CascadingFailureScenario,
            "DNSResolutionFailure": DNSResolutionFailureScenario,
            "CPUThrottling": CPUThrottlingScenario,
            "PodEviction": PodEvictionScenario,
            "APIServerDegradation": APIServerDegradationScenario,
        }

    def pick_random_scenario(self, cluster: str) -> Any:
        registry = self._get_registry()
        names = list(SCENARIO_WEIGHTS.keys())
        weights = [SCENARIO_WEIGHTS[n] for n in names]
        chosen = random.choices(names, weights=weights, k=1)[0]
        incident_id = f"INC-{uuid.uuid4().hex[:12].upper()}"
        return registry[chosen](cluster=cluster, incident_id=incident_id)

    async def generate_incident_stream(self, scenario: Any, cluster: str) -> list[dict]:
        return await scenario.generate_logs()
