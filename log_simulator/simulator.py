"""
AEGIS Log Simulator — Main entry point.
Streams synthetic multi-cluster Kubernetes logs and triggers orchestration on incidents.
"""
from __future__ import annotations

import asyncio
import json
import random
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator

import structlog
from sqlalchemy import create_engine, text

from config.settings import settings
from log_simulator.log_generator import LogGenerator
from log_simulator.event_generator import EventGenerator
from log_simulator.noise_injector import NoiseInjector
from scenarios.scenario_engine import ScenarioEngine

logger = structlog.get_logger(__name__)


class KubernetesLogSimulator:
    """
    Streams synthetic multi-cluster Kubernetes logs with realistic incident injection.
    Produces structured JSON logs, events, node metrics, pod metrics, and Prometheus alerts.

    Incident detection threshold: 5 logs with the same incident_id triggers orchestration.
    """

    CLUSTERS = [
        "payment-prod",
        "customer-api-prod",
        "analytics-prod",
        "monitoring-cluster",
        "ml-serving-prod",
    ]

    def __init__(self):
        self.log_generator = LogGenerator()
        self.event_generator = EventGenerator()
        self.noise_injector = NoiseInjector(noise_ratio=settings.noise_ratio)
        self.scenario_engine = ScenarioEngine()
        self.engine = create_engine(settings.database_url)
        self.active_incidents: dict[str, dict] = {}

    async def stream_logs(self) -> AsyncGenerator[dict, None]:
        """Yields a continuous stream of structured log entries across all clusters."""
        while True:
            cluster = random.choice(self.CLUSTERS)

            if random.random() < settings.incident_probability:
                scenario = self.scenario_engine.pick_random_scenario(cluster)
                incident_logs = await self.scenario_engine.generate_incident_stream(
                    scenario, cluster
                )
                for log_entry in incident_logs:
                    yield log_entry
                    await asyncio.sleep(0.1)
            else:
                normal_logs = self.log_generator.generate_normal_batch(
                    cluster, count=random.randint(3, 8)
                )
                # Periodically emit node metrics and ingress logs
                if random.random() < 0.3:
                    normal_logs.append(self.log_generator.generate_node_metric(cluster))
                if random.random() < 0.2:
                    normal_logs.append(self.log_generator.generate_ingress_log(cluster))

                noisy_logs = self.noise_injector.inject(normal_logs)
                for log_entry in noisy_logs:
                    yield log_entry
                    await asyncio.sleep(0.05)

            await asyncio.sleep(settings.log_stream_interval_seconds)

    async def run(self):
        """Main simulator loop — streams logs and triggers incident orchestration."""
        logger.info("simulator.starting", clusters=self.CLUSTERS,
                    incident_probability=settings.incident_probability)

        from agents.orchestrator import OrchestratorAgent
        orchestrator = OrchestratorAgent()

        async for log_entry in self.stream_logs():
            logger.debug("log.emitted",
                        cluster=log_entry.get("cluster"),
                        log_type=log_entry.get("log_type"),
                        incident_id=log_entry.get("incident_id"))

            self._persist_log(log_entry)

            incident_id = log_entry.get("incident_id")
            if incident_id:
                if incident_id not in self.active_incidents:
                    self.active_incidents[incident_id] = {
                        "incident_id": incident_id,
                        "cluster": log_entry["cluster"],
                        "logs": [],
                        "started_at": log_entry["timestamp"],
                    }
                self.active_incidents[incident_id]["logs"].append(log_entry)

                if len(self.active_incidents[incident_id]["logs"]) >= 5:
                    bundle = self.active_incidents.pop(incident_id)
                    logger.info("orchestrator.triggered", incident_id=incident_id,
                               cluster=bundle["cluster"])
                    asyncio.create_task(orchestrator.handle_incident(bundle))

    def _persist_log(self, log_entry: dict):
        """Upsert incident record on first appearance; append logs on subsequent entries."""
        if not log_entry.get("incident_id"):
            return
        try:
            with self.engine.connect() as conn:
                conn.execute(
                    text("""
                        INSERT INTO incidents (
                            incident_id, cluster_name, namespace, workload,
                            incident_type, severity, status, raw_logs, created_at
                        )
                        VALUES (
                            :incident_id, :cluster, :namespace, :workload,
                            :incident_type, :severity, 'open', CAST(:raw_logs AS jsonb), :created_at
                        )
                        ON CONFLICT (incident_id) DO UPDATE
                            SET raw_logs = incidents.raw_logs || CAST(:raw_logs AS jsonb),
                                updated_at = NOW()
                    """),
                    {
                        "incident_id": log_entry["incident_id"],
                        "cluster": log_entry["cluster"],
                        "namespace": log_entry.get("namespace", "default"),
                        "workload": log_entry.get("workload", "unknown"),
                        "incident_type": log_entry.get("incident_type", "unknown"),
                        "severity": log_entry.get("severity", "SEV-3"),
                        "raw_logs": json.dumps([log_entry]),
                        "created_at": log_entry["timestamp"],
                    }
                )
                conn.commit()
        except Exception as e:
            logger.error("simulator.persist_failed", error=str(e))


if __name__ == "__main__":
    simulator = KubernetesLogSimulator()
    asyncio.run(simulator.run())
