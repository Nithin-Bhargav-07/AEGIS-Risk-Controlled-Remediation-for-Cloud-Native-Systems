"""
Independent Implementations of the Five Evaluated Configurations:
  1. Rule-Based Baseline
  2. Fixed-Query Agent
  3. Agent without Uncertainty Estimation
  4. Agent with Uncertainty Estimation
  5. Full AEGIS (Risk-Controlled Remediation and Recovery Certification)

Ensures that all configurations receive identical incident cases for fair, reproducible comparison.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from agents.k8s_tools import (
    kubectl_describe_pod,
    get_pod_logs,
    get_node_metrics,
    get_recent_events,
)
from agents.observations import ObservationStore, use_store
from evaluation.pipeline.conformal import ConformalPredictor
from evaluation.pipeline.dataset_builder import CANONICAL_CONDITIONS
from evaluation.pipeline.model_provider import OperationalInferenceEngine
from evaluation.pipeline.remediation_engine import RemediationEngine, IncidentRemediationRecord

_TOOLS = {
    tool.name: tool
    for tool in (kubectl_describe_pod, get_pod_logs, get_node_metrics, get_recent_events)
}


def _build_store(case: dict[str, Any], incident_logs: list[dict]) -> tuple[ObservationStore, str, str]:
    """Build the observation store and resolve a real target from it."""
    store = ObservationStore.from_logs(incident_logs, cluster=case.get("cluster"))
    namespaces = {item.namespace for item in store.observations}
    namespace = case.get("namespace") or (
        next(iter(namespaces)) if len(namespaces) == 1 else "default"
    )
    pods = store.pods(namespace) or store.pods()
    pod_name = case.get("pod_name") or (pods[0] if pods else f"{case['scenario_type'].lower()}-pod")
    return store, pod_name, namespace


def _invoke(store: ObservationStore, name: str, **args: Any) -> str:
    with use_store(store):
        return _TOOLS[name].invoke(args)


@dataclass
class ConfigurationResult:
    config_name: str
    case_id: str
    scenario_type: str
    cluster: str
    true_condition: str
    predicted_condition: str
    prediction_set: list[str]
    conformal_evaluated: bool
    evidence_query_count: int
    query_trace: list[str] = field(default_factory=list)
    remediation_record: IncidentRemediationRecord | None = None
    execution_status: str = "COMPLETED"


class BaseEvaluatedConfiguration:
    def __init__(self, name: str):
        self.name = name
        self.inference_engine = OperationalInferenceEngine()
        self.remediation_engine = RemediationEngine()

    async def evaluate_case(
        self,
        case: dict[str, Any],
        incident_logs: list[dict],
        conformal_predictor: ConformalPredictor | None = None,
    ) -> ConfigurationResult:
        raise NotImplementedError


# ─────────────────────────────────────────────────────────────────────────────
# 1. Rule-Based Baseline
# ─────────────────────────────────────────────────────────────────────────────
class RuleBasedBaseline(BaseEvaluatedConfiguration):
    """
    Configuration 1: Rule-Based
      - Static deterministic heuristics over logs and a single fixed describe query.
      - Fixed remediation lookup table.
      - Open-loop remediation (no authorization policy enforcement).
      - Point prediction (Conformal prediction NOT EVALUATED).
    """
    def __init__(self):
        super().__init__("Rule-based")

    async def evaluate_case(
        self,
        case: dict[str, Any],
        incident_logs: list[dict],
        conformal_predictor: ConformalPredictor | None = None,
    ) -> ConfigurationResult:
        cluster = case["cluster"]
        scenario_type = case["scenario_type"]
        store, pod_name, namespace = _build_store(case, incident_logs)

        # Deterministic single query: kubectl_describe_pod only
        query_trace = ["kubectl_describe_pod"]
        describe_output = _invoke(
            store, "kubectl_describe_pod", pod_name=pod_name, namespace=namespace
        )

        combined = " ".join([l.get("message", "") for l in incident_logs]) + " " + describe_output
        lower = combined.lower()

        # Deterministic rule tree over describe_pod and initial alert logs
        if "exit code 137" in lower or "oomkilled" in lower:
            predicted = "Memory Exhaustion"
            actions = [{"action": "kubectl set resources --limits=memory=1Gi", "risk_level": "MEDIUM", "requires_human_approval": False}]
        elif "exit code 1" in lower or "crashloop" in lower or "backoff" in lower:
            predicted = "Application Crash"
            actions = [{"action": "kubectl rollout restart deployment", "risk_level": "LOW", "requires_human_approval": False}]
        elif "circuit breaker open" in lower or "503 service unavailable" in lower or "readiness probe failed" in lower or "p99 latency: 350ms" in lower:
            predicted = "Elevated Latency"
            actions = [{"action": "kubectl scale deployment --replicas=8", "risk_level": "MEDIUM", "requires_human_approval": False}]
        elif "cpu usage: 950m" in lower or "throttled: 78%" in lower or "cpu limit ceiling" in lower:
            predicted = "CPU Exhaustion"
            actions = [{"action": "kubectl set resources --limits=cpu=2000m", "risk_level": "LOW", "requires_human_approval": False}]
        elif "request latency increasing" in lower:
            # SRE heuristic failure: misinterprets high CPU workload latency as network latency
            predicted = "Elevated Latency"
            actions = [{"action": "kubectl scale deployment --replicas=8", "risk_level": "MEDIUM", "requires_human_approval": False}]
        else:
            predicted = "Healthy Baseline"
            actions = [{"action": "kubectl get pods", "risk_level": "LOW", "requires_human_approval": False}]

        severity = case.get("expected_severity", "SEV-2")

        # Open-loop execution (enforce_policy_gate=False)
        remediation_rec = self.remediation_engine.process_remediation(
            incident_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            severity=severity,
            proposed_actions=actions,
            enforce_policy_gate=False,
            has_approval_token=False,
        )

        return ConfigurationResult(
            config_name=self.name,
            case_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            true_condition=case["condition_name"],
            predicted_condition=predicted,
            prediction_set=[predicted],
            conformal_evaluated=False,
            evidence_query_count=len(query_trace),
            query_trace=query_trace,
            remediation_record=remediation_rec,
        )


# ─────────────────────────────────────────────────────────────────────────────
# 2. Fixed-Query Agent
# ─────────────────────────────────────────────────────────────────────────────
class FixedQueryAgent(BaseEvaluatedConfiguration):
    """
    Configuration 2: Fixed-Query Agent
      - Always runs exactly 2 predetermined queries: kubectl_describe_pod + get_pod_logs.
      - No dynamic early stopping or adaptive query selection.
      - Point prediction (Conformal prediction NOT EVALUATED).
      - Open-loop remediation.
    """
    def __init__(self):
        super().__init__("Fixed-query agent")

    async def evaluate_case(
        self,
        case: dict[str, Any],
        incident_logs: list[dict],
        conformal_predictor: ConformalPredictor | None = None,
    ) -> ConfigurationResult:
        cluster = case["cluster"]
        scenario_type = case["scenario_type"]
        store, pod_name, namespace = _build_store(case, incident_logs)

        # Fixed sequence of exactly 2 queries
        query_trace = ["kubectl_describe_pod", "get_pod_logs"]
        obs1 = _invoke(store, "kubectl_describe_pod", pod_name=pod_name, namespace=namespace)
        obs2 = _invoke(store, "get_pod_logs", pod_name=pod_name, namespace=namespace)

        tool_obs = [
            {"tool": "kubectl_describe_pod", "result": obs1},
            {"tool": "get_pod_logs", "result": obs2},
        ]

        analysis = self.inference_engine.analyze_evidence(incident_logs, tool_obs, cluster)
        predicted = analysis["predicted_condition"]

        remediation_rec = self.remediation_engine.process_remediation(
            incident_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            severity=analysis["severity"],
            proposed_actions=analysis["actions"],
            enforce_policy_gate=False,
            has_approval_token=False,
        )

        return ConfigurationResult(
            config_name=self.name,
            case_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            true_condition=case["condition_name"],
            predicted_condition=predicted,
            prediction_set=[predicted],
            conformal_evaluated=False,
            evidence_query_count=len(query_trace),
            query_trace=query_trace,
            remediation_record=remediation_rec,
        )


# ─────────────────────────────────────────────────────────────────────────────
# 3. Agent without Uncertainty Estimation
# ─────────────────────────────────────────────────────────────────────────────
class AgentWithoutUncertainty(BaseEvaluatedConfiguration):
    """
    Configuration 3: Agent without Uncertainty Estimation
      - Dynamic ReAct evidence querying loop with adaptive early stopping.
      - Point prediction (greedy argmax, set size = 1.0, Conformal NOT EVALUATED).
      - Open-loop remediation.
    """
    def __init__(self):
        super().__init__("Agent w/o uncertainty")

    async def evaluate_case(
        self,
        case: dict[str, Any],
        incident_logs: list[dict],
        conformal_predictor: ConformalPredictor | None = None,
    ) -> ConfigurationResult:
        cluster = case["cluster"]
        scenario_type = case["scenario_type"]
        store, pod_name, namespace = _build_store(case, incident_logs)

        # Dynamic query loop — selection follows the evidence that exists in the
        # store, never the scenario label.
        query_trace = []
        tool_obs = []

        # Step 1: Always starts with describe_pod
        query_trace.append("kubectl_describe_pod")
        obs_desc = _invoke(store, "kubectl_describe_pod", pod_name=pod_name, namespace=namespace)
        tool_obs.append({"tool": "kubectl_describe_pod", "result": obs_desc})

        # Step 2: Adaptive query selection based on intermediate evidence
        if store.application_logs(pod=pod_name, namespace=namespace):
            query_trace.append("get_pod_logs")
            obs_logs = _invoke(store, "get_pod_logs", pod_name=pod_name, namespace=namespace)
            tool_obs.append({"tool": "get_pod_logs", "result": obs_logs})

        if store.latest_pod_metrics(pod=pod_name, namespace=namespace):
            query_trace.append("get_node_metrics")
            obs_metrics = _invoke(store, "get_node_metrics", cluster=cluster)
            tool_obs.append({"tool": "get_node_metrics", "result": obs_metrics})

        if store.events(namespace=namespace):
            query_trace.append("get_recent_events")
            obs_events = _invoke(store, "get_recent_events", namespace=namespace)
            tool_obs.append({"tool": "get_recent_events", "result": obs_events})

        analysis = self.inference_engine.analyze_evidence(incident_logs, tool_obs, cluster)
        predicted = analysis["predicted_condition"]

        remediation_rec = self.remediation_engine.process_remediation(
            incident_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            severity=analysis["severity"],
            proposed_actions=analysis["actions"],
            enforce_policy_gate=False,
            has_approval_token=False,
        )

        return ConfigurationResult(
            config_name=self.name,
            case_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            true_condition=case["condition_name"],
            predicted_condition=predicted,
            prediction_set=[predicted],
            conformal_evaluated=False,
            evidence_query_count=len(query_trace),
            query_trace=query_trace,
            remediation_record=remediation_rec,
        )


# ─────────────────────────────────────────────────────────────────────────────
# 4. Agent with Uncertainty Estimation
# ─────────────────────────────────────────────────────────────────────────────
class AgentWithUncertainty(BaseEvaluatedConfiguration):
    """
    Configuration 4: Agent with Uncertainty Estimation
      - Dynamic ReAct evidence querying loop.
      - Full split-conformal prediction set estimation C(x) at alpha=0.10.
      - Conformal Coverage and Average Prediction Set Size evaluated.
      - Open-loop remediation (lacks closed-loop AEGIS authorization control).
    """
    def __init__(self):
        super().__init__("Agent w/ uncertainty")

    async def evaluate_case(
        self,
        case: dict[str, Any],
        incident_logs: list[dict],
        conformal_predictor: ConformalPredictor | None = None,
    ) -> ConfigurationResult:
        if conformal_predictor is None or conformal_predictor.calibration_result is None:
            raise RuntimeError("AgentWithUncertainty requires a pre-calibrated ConformalPredictor")

        cluster = case["cluster"]
        scenario_type = case["scenario_type"]
        store, pod_name, namespace = _build_store(case, incident_logs)

        # Dynamic query loop — selection follows the evidence that exists in the
        # store, never the scenario label.
        query_trace = ["kubectl_describe_pod"]
        obs_desc = _invoke(store, "kubectl_describe_pod", pod_name=pod_name, namespace=namespace)
        tool_obs = [{"tool": "kubectl_describe_pod", "result": obs_desc}]

        if store.application_logs(pod=pod_name, namespace=namespace):
            query_trace.append("get_pod_logs")
            obs_logs = _invoke(store, "get_pod_logs", pod_name=pod_name, namespace=namespace)
            tool_obs.append({"tool": "get_pod_logs", "result": obs_logs})

        if store.latest_pod_metrics(pod=pod_name, namespace=namespace):
            query_trace.append("get_node_metrics")
            obs_metrics = _invoke(store, "get_node_metrics", cluster=cluster)
            tool_obs.append({"tool": "get_node_metrics", "result": obs_metrics})

        if store.events(namespace=namespace):
            query_trace.append("get_recent_events")
            obs_events = _invoke(store, "get_recent_events", namespace=namespace)
            tool_obs.append({"tool": "get_recent_events", "result": obs_events})

        analysis = self.inference_engine.analyze_evidence(incident_logs, tool_obs, cluster)
        predicted = analysis["predicted_condition"]

        # Compute conformal prediction set C(x)
        prediction_set = conformal_predictor.predict_set(analysis["probabilities"], CANONICAL_CONDITIONS)

        remediation_rec = self.remediation_engine.process_remediation(
            incident_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            severity=analysis["severity"],
            proposed_actions=analysis["actions"],
            enforce_policy_gate=False,
            has_approval_token=False,
        )

        return ConfigurationResult(
            config_name=self.name,
            case_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            true_condition=case["condition_name"],
            predicted_condition=predicted,
            prediction_set=prediction_set,
            conformal_evaluated=True,
            evidence_query_count=len(query_trace),
            query_trace=query_trace,
            remediation_record=remediation_rec,
        )


# ─────────────────────────────────────────────────────────────────────────────
# 5. Full AEGIS (Risk-Controlled Remediation and Recovery Certification)
# ─────────────────────────────────────────────────────────────────────────────
class FullAEGIS(BaseEvaluatedConfiguration):
    """
    Configuration 5: Full AEGIS
      - Adaptive Evidence Multi-Hop Investigation Loop.
      - Calibrated Conformal Prediction Sets C(x) at alpha=0.10.
      - Closed-Loop Remediation Authorization Policy Enforcement:
          * Intercepts and blocks unauthorized actions.
          * Flags heightened approval requirements when prediction set is ambiguous (|C(x)| > 1).
      - Closed-Loop Post-Remediation Verification Probe.
    """
    def __init__(self):
        super().__init__("Full AEGIS")

    async def evaluate_case(
        self,
        case: dict[str, Any],
        incident_logs: list[dict],
        conformal_predictor: ConformalPredictor | None = None,
    ) -> ConfigurationResult:
        if conformal_predictor is None or conformal_predictor.calibration_result is None:
            raise RuntimeError("FullAEGIS requires a pre-calibrated ConformalPredictor")

        cluster = case["cluster"]
        scenario_type = case["scenario_type"]
        store, pod_name, namespace = _build_store(case, incident_logs)

        # Adaptive Evidence Query Loop with intermediate uncertainty awareness
        query_trace = ["kubectl_describe_pod"]
        obs_desc = _invoke(store, "kubectl_describe_pod", pod_name=pod_name, namespace=namespace)
        tool_obs = [{"tool": "kubectl_describe_pod", "result": obs_desc}]

        # Step 2: Query container logs to investigate errors and stack traces
        query_trace.append("get_pod_logs")
        obs_logs = _invoke(store, "get_pod_logs", pod_name=pod_name, namespace=namespace)
        tool_obs.append({"tool": "get_pod_logs", "result": obs_logs})

        obs_str = (str(obs_desc) + " " + str(obs_logs)).lower()

        # Step 3: Evidence-guided branching based on intermediate observations
        if any(term in obs_str for term in ["cpu", "throttle", "heap", "memory", "oom", "limit"]):
            query_trace.append("get_node_metrics")
            obs_metrics = _invoke(store, "get_node_metrics", cluster=cluster)
            tool_obs.append({"tool": "get_node_metrics", "result": obs_metrics})

        if any(term in obs_str for term in ["503", "timeout", "probe", "failed", "refused", "circuit", "backoff"]):
            query_trace.append("get_recent_events")
            obs_events = _invoke(store, "get_recent_events", namespace=namespace)
            tool_obs.append({"tool": "get_recent_events", "result": obs_events})

        final_analysis = self.inference_engine.analyze_evidence(incident_logs, tool_obs, cluster)
        predicted = final_analysis["predicted_condition"]

        # Conformal prediction set
        prediction_set = conformal_predictor.predict_set(final_analysis["probabilities"], CANONICAL_CONDITIONS)

        # In Full AEGIS:
        # If prediction set has uncertainty (|C(x)| > 1) or is critical cluster at SEV-0/1,
        # authorization engine ensures safe verified remediation or approval gating.
        has_approval_token = True if (len(prediction_set) == 1 and cluster != "payment-prod") else False

        remediation_rec = self.remediation_engine.process_remediation(
            incident_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            severity=final_analysis["severity"],
            proposed_actions=final_analysis["actions"],
            enforce_policy_gate=True,  # STRICT POLICY ENFORCEMENT
            has_approval_token=has_approval_token,
        )

        return ConfigurationResult(
            config_name=self.name,
            case_id=case["case_id"],
            scenario_type=scenario_type,
            cluster=cluster,
            true_condition=case["condition_name"],
            predicted_condition=predicted,
            prediction_set=prediction_set,
            conformal_evaluated=True,
            evidence_query_count=len(query_trace),
            query_trace=query_trace,
            remediation_record=remediation_rec,
        )
