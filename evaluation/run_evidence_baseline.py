"""
Baseline evidence-quality run: clean vs degraded vs adversarial observability.

This is the sprint-1 baseline required by the v2 plan. For every scenario,
cluster, and observability condition it:

1. builds an evidence snapshot from the scenario's raw observations
   (label-free :class:`ObservationStore` → :class:`EvidenceSet`),
2. applies the observability condition (clean / degraded / adversarial),
3. scores the snapshot with the OACG gate, and
4. records both the *no-gate* baseline (always acts on the incident) and the
   gated decision (acts only when ``gate == "pass"``; otherwise abstains).

The run is deterministic (fixed seeds) and makes no network or LLM calls.
Results are written to ``evaluation/results/evidence_baseline.json``.

Usage:
    python -m evaluation.run_evidence_baseline
"""
from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from aegis.evidence.collectors import evidence_from_observations
from aegis.evidence.degradation import CONDITIONS, apply_condition
from aegis.evidence.quality import evaluate_quality
from agents.observations import ObservationStore

SCENARIOS = [
    "HealthyBaseline",
    "CrashLoopBackOff",
    "APILatencySpike",
    "CPUThrottling",
    "OOMKilled",
]
CLUSTERS = [
    "payment-prod",
    "customer-api-prod",
    "analytics-prod",
    "ml-serving-prod",
    "monitoring-cluster",
]
SEEDS = [11, 23, 37]

RESULTS_PATH = Path(__file__).resolve().parent / "results" / "evidence_baseline.json"


def _scenario_class(name: str):
    from scenarios.api_latency import APILatencySpikeScenario
    from scenarios.cpu_throttling import CPUThrottlingScenario
    from scenarios.crashloop import CrashLoopBackOffScenario
    from scenarios.healthy_baseline import HealthyBaselineScenario
    from scenarios.oomkilled import OOMKilledScenario

    return {
        "HealthyBaseline": HealthyBaselineScenario,
        "CrashLoopBackOff": CrashLoopBackOffScenario,
        "APILatencySpike": APILatencySpikeScenario,
        "CPUThrottling": CPUThrottlingScenario,
        "OOMKilled": OOMKilledScenario,
    }[name]


async def _generate_logs(scenario_type: str, cluster: str, incident_id: str, seed: int) -> list[dict]:
    random.seed(seed)
    np.random.seed(seed)
    cls = _scenario_class(scenario_type)
    try:
        scenario = cls(cluster=cluster, incident_id=incident_id, seed=seed)
    except TypeError:
        scenario = cls(cluster=cluster, incident_id=incident_id)
    return await scenario.generate_logs()


async def run_baseline() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for scenario_type in SCENARIOS:
        for cluster in CLUSTERS:
            for seed in SEEDS:
                incident_id = f"BASE-{scenario_type}-{cluster}-{seed}"
                logs = await _generate_logs(scenario_type, cluster, incident_id, seed)
                store = ObservationStore.from_logs(logs, cluster=cluster)
                base_evidence = evidence_from_observations(store, cluster=cluster)
                for condition in CONDITIONS:
                    items = apply_condition(
                        base_evidence.items,
                        condition,
                        now=base_evidence.now,
                        seed=seed,
                    )
                    snapshot = type(base_evidence)(
                        items=items,
                        expected_signals=set(base_evidence.expected_signals),
                        now=base_evidence.now,
                    )
                    quality = evaluate_quality(snapshot)
                    rows.append(
                        {
                            "incident_id": incident_id,
                            "scenario_type": scenario_type,
                            "cluster": cluster,
                            "seed": seed,
                            "condition": condition,
                            "sources": sorted({item.source for item in items}),
                            "item_count": len(items),
                            "completeness": round(quality.completeness, 4),
                            "freshness": round(quality.freshness, 4),
                            "consistency": round(quality.consistency, 4),
                            "corroboration": round(quality.corroboration, 4),
                            "overall": round(quality.overall, 4),
                            "gate": quality.gate,
                            "missing": quality.missing,
                            "stale": quality.stale,
                            "conflicts": quality.conflicts,
                            "no_gate_acts": True,
                            "gated_acts": quality.gate == "pass",
                        }
                    )

    summary: dict[str, dict[str, Any]] = {}
    for condition in CONDITIONS:
        subset = [row for row in rows if row["condition"] == condition]
        summary[condition] = {
            "n": len(subset),
            "mean_overall": round(
                sum(row["overall"] for row in subset) / max(len(subset), 1), 4
            ),
            "mean_completeness": round(
                sum(row["completeness"] for row in subset) / max(len(subset), 1), 4
            ),
            "mean_freshness": round(
                sum(row["freshness"] for row in subset) / max(len(subset), 1), 4
            ),
            "mean_consistency": round(
                sum(row["consistency"] for row in subset) / max(len(subset), 1), 4
            ),
            "mean_corroboration": round(
                sum(row["corroboration"] for row in subset) / max(len(subset), 1), 4
            ),
            "gate_pass_rate": round(
                sum(1 for row in subset if row["gate"] == "pass") / max(len(subset), 1), 4
            ),
            "gate_acquire_rate": round(
                sum(1 for row in subset if row["gate"] == "acquire") / max(len(subset), 1), 4
            ),
            "gate_abstain_rate": round(
                sum(1 for row in subset if row["gate"] == "abstain") / max(len(subset), 1), 4
            ),
            "no_gate_act_rate": 1.0,
            "gated_act_rate": round(
                sum(1 for row in subset if row["gated_acts"]) / max(len(subset), 1), 4
            ),
        }

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "design": {
            "scenarios": SCENARIOS,
            "clusters": CLUSTERS,
            "seeds": SEEDS,
            "conditions": list(CONDITIONS),
            "expected_signals": sorted(base_evidence.expected_signals),
            "n_rows": len(rows),
            "llm_calls": 0,
        },
        "summary": summary,
        "rows": rows,
    }

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def _print_summary(payload: dict[str, Any]) -> None:
    print("\nAEGIS evidence baseline — clean vs degraded vs adversarial observability")
    print("=" * 78)
    header = f"{'condition':<13}{'n':>5}{'overall':>10}{'compl':>8}{'fresh':>8}{'consist':>9}{'corrob':>8}{'pass':>8}{'acq':>7}{'abstain':>9}"
    print(header)
    print("-" * len(header))
    for condition in CONDITIONS:
        s = payload["summary"][condition]
        print(
            f"{condition:<13}{s['n']:>5}{s['mean_overall']:>10.3f}"
            f"{s['mean_completeness']:>8.3f}{s['mean_freshness']:>8.3f}"
            f"{s['mean_consistency']:>9.3f}{s['mean_corroboration']:>8.3f}"
            f"{s['gate_pass_rate']:>8.1%}{s['gate_acquire_rate']:>7.1%}"
            f"{s['gate_abstain_rate']:>9.1%}"
        )
    print(f"\nNo-gate baseline acts on 100% of incidents in every condition.")
    print(f"Results written to {RESULTS_PATH}")


def main() -> dict[str, Any]:
    payload = asyncio.run(run_baseline())
    _print_summary(payload)
    return payload


if __name__ == "__main__":
    main()
