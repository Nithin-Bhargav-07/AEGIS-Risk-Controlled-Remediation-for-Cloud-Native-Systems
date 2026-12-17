"""
Dataset Builder for Controlled Experimental Evaluation.

Generates reproducible calibration and test incident datasets covering the five planned scenarios:
  1. Healthy Baseline
  2. Application Crash (CrashLoopBackOff)
  3. Elevated Request Latency (APILatencySpike)
  4. CPU Exhaustion (CPUThrottling)
  5. Memory Exhaustion (OOMKilled)

Ensures separate seeds and disjoint data splits for conformal calibration and testing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CANONICAL_CONDITIONS = [
    "Healthy Baseline",
    "Application Crash",
    "Elevated Latency",
    "CPU Exhaustion",
    "Memory Exhaustion",
]

SCENARIO_MAPPING = {
    "HealthyBaseline": ("Healthy Baseline", 0),
    "CrashLoopBackOff": ("Application Crash", 1),
    "APILatencySpike": ("Elevated Latency", 2),
    "CPUThrottling": ("CPU Exhaustion", 3),
    "OOMKilled": ("Memory Exhaustion", 4),
}

CLUSTERS = [
    "payment-prod",
    "customer-api-prod",
    "analytics-prod",
    "ml-serving-prod",
    "monitoring-cluster",
]

EXPECTED_SEVERITIES = {
    ("HealthyBaseline", "payment-prod"): "SEV-4",
    ("HealthyBaseline", "customer-api-prod"): "SEV-4",
    ("HealthyBaseline", "analytics-prod"): "SEV-4",
    ("HealthyBaseline", "ml-serving-prod"): "SEV-4",
    ("HealthyBaseline", "monitoring-cluster"): "SEV-4",

    ("CrashLoopBackOff", "payment-prod"): "SEV-1",
    ("CrashLoopBackOff", "customer-api-prod"): "SEV-2",
    ("CrashLoopBackOff", "analytics-prod"): "SEV-2",
    ("CrashLoopBackOff", "ml-serving-prod"): "SEV-2",
    ("CrashLoopBackOff", "monitoring-cluster"): "SEV-2",

    ("APILatencySpike", "payment-prod"): "SEV-0",
    ("APILatencySpike", "customer-api-prod"): "SEV-1",
    ("APILatencySpike", "analytics-prod"): "SEV-1",
    ("APILatencySpike", "ml-serving-prod"): "SEV-1",
    ("APILatencySpike", "monitoring-cluster"): "SEV-1",

    ("CPUThrottling", "payment-prod"): "SEV-2",
    ("CPUThrottling", "customer-api-prod"): "SEV-3",
    ("CPUThrottling", "analytics-prod"): "SEV-3",
    ("CPUThrottling", "ml-serving-prod"): "SEV-3",
    ("CPUThrottling", "monitoring-cluster"): "SEV-3",

    ("OOMKilled", "payment-prod"): "SEV-1",
    ("OOMKilled", "customer-api-prod"): "SEV-2",
    ("OOMKilled", "analytics-prod"): "SEV-2",
    ("OOMKilled", "ml-serving-prod"): "SEV-2",
    ("OOMKilled", "monitoring-cluster"): "SEV-2",
}


def build_incident_case(case_id: str, scenario_type: str, cluster: str, seed: int) -> dict[str, Any]:
    cond_name, cond_idx = SCENARIO_MAPPING[scenario_type]
    severity = EXPECTED_SEVERITIES.get((scenario_type, cluster), "SEV-2")

    # Critical cluster at SEV-0/1 requires authorization
    requires_approval = cluster == "payment-prod" and severity in ("SEV-0", "SEV-1")

    return {
        "case_id": case_id,
        "seed": seed,
        "scenario_type": scenario_type,
        "condition_name": cond_name,
        "condition_index": cond_idx,
        "cluster": cluster,
        "expected_severity": severity,
        "requires_human_approval_ground_truth": requires_approval,
    }


def generate_evaluation_datasets(
    datasets_dir: Path | None = None,
    cal_count_per_scenario: int = 10,
    test_count_per_scenario: int = 20,
) -> tuple[list[dict], list[dict]]:
    """
    Generate calibration and test datasets with strict seed isolation.
    """
    if datasets_dir is None:
        datasets_dir = Path(__file__).resolve().parent.parent / "datasets"
    datasets_dir.mkdir(parents=True, exist_ok=True)

    scenarios = list(SCENARIO_MAPPING.keys())

    # Calibration dataset (seeds 1001-1050)
    calibration_cases = []
    cal_idx = 1
    for s_idx, scenario in enumerate(scenarios):
        for rep in range(cal_count_per_scenario):
            seed = 1000 + (s_idx * cal_count_per_scenario) + rep + 1
            cluster = CLUSTERS[(s_idx + rep) % len(CLUSTERS)]
            case_id = f"CAL-{cal_idx:03d}"
            case = build_incident_case(case_id, scenario, cluster, seed)
            calibration_cases.append(case)
            cal_idx += 1

    # Test dataset (seeds 2001-2100)
    test_cases = []
    test_idx = 1
    for s_idx, scenario in enumerate(scenarios):
        for rep in range(test_count_per_scenario):
            seed = 2000 + (s_idx * test_count_per_scenario) + rep + 1
            cluster = CLUSTERS[(s_idx + rep) % len(CLUSTERS)]
            case_id = f"TEST-{test_idx:03d}"
            case = build_incident_case(case_id, scenario, cluster, seed)
            test_cases.append(case)
            test_idx += 1

    cal_path = datasets_dir / "calibration_dataset.json"
    with open(cal_path, "w") as f:
        json.dump(calibration_cases, f, indent=2)

    test_path = datasets_dir / "test_dataset.json"
    with open(test_path, "w") as f:
        json.dump(test_cases, f, indent=2)

    return calibration_cases, test_cases


if __name__ == "__main__":
    cal, test = generate_evaluation_datasets()
    print(f"Generated {len(cal)} calibration cases and {len(test)} test cases.")
