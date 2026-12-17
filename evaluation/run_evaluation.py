"""
AEGIS Full Evaluation Runner.

Runs the AI Judge against a gold-truth evaluation dataset and produces
a comprehensive evaluation report.

Usage:
    python -m evaluation.run_evaluation
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import structlog

from config.settings import settings
from evaluation.metrics import MetricsComputer

logger = structlog.get_logger(__name__)


async def run_gold_truth_evaluation():
    """Run AI Judge against gold-truth dataset."""
    from agents.orchestrator import OrchestratorAgent
    from agents.judge_agent import JudgeAgent

    dataset_path = Path(__file__).parent / "datasets" / "gold_truth.json"
    if not dataset_path.exists():
        logger.error("evaluation.dataset_missing", path=str(dataset_path))
        return

    with open(dataset_path) as f:
        dataset = json.load(f)

    orchestrator = OrchestratorAgent()
    judge = JudgeAgent()

    results = []
    logger.info("evaluation.starting", cases=len(dataset))

    for i, case in enumerate(dataset):
        logger.info("evaluation.case", index=i + 1, total=len(dataset),
                   incident_type=case.get("incident_type"))
        try:
            # Build synthetic incident bundle from gold-truth case
            from scenarios.scenario_engine import ScenarioEngine
            import uuid

            cluster = case.get("cluster", "customer-api-prod")
            incident_type = case["incident_type"]
            incident_id = f"EVAL-{uuid.uuid4().hex[:8].upper()}"

            engine = ScenarioEngine()
            registry = engine._get_registry()

            if incident_type in registry:
                scenario = registry[incident_type](cluster=cluster, incident_id=incident_id)
                logs = await engine.generate_incident_stream(scenario, cluster)
            else:
                logger.warning("evaluation.unknown_type", incident_type=incident_type)
                continue

            bundle = {"incident_id": incident_id, "cluster": cluster, "logs": logs}
            final_state = await orchestrator.handle_incident(bundle)

            eval_record = final_state.get("evaluation", {})
            eval_record["gold_truth"] = case.get("expected", {})
            eval_record["incident_id"] = incident_id

            results.append(eval_record)

        except Exception as e:
            logger.error("evaluation.case_failed", case_idx=i, error=str(e))

    # Generate report
    await _write_report(results)
    return results


async def _write_report(results: list[dict]):
    """Write evaluation report to disk."""
    reports_dir = Path(__file__).parent / "reports"
    reports_dir.mkdir(exist_ok=True)

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    report_path = reports_dir / f"evaluation_report_{timestamp}.json"

    with open(report_path, "w") as f:
        json.dump(results, f, indent=2, default=str)

    logger.info("evaluation.report_written", path=str(report_path))

    # Print scorecard to stdout
    computer = MetricsComputer()
    metrics = computer.compute()
    print("\n" + metrics.to_scorecard())


if __name__ == "__main__":
    asyncio.run(run_gold_truth_evaluation())
