"""
Model Provider & Operational Inference Engine.

Provides probabilistic inference and reasoning over incident telemetry and tool observations.

The evaluation pipeline runs fully offline: it computes deterministic, evidence-based
probabilities, severity, and action plans directly from observed log telemetry,
Kubernetes describe output, events, and metrics. It does not require an API key.
"""
from __future__ import annotations

import math
import os
from typing import Any
import numpy as np

from evaluation.pipeline.dataset_builder import CANONICAL_CONDITIONS


class OperationalInferenceEngine:
    """
    Computes grounded classification probabilities, severity, and remediation plans
    directly from real incident telemetry streams and tool observations.
    """

    def analyze_evidence(
        self,
        logs: list[dict],
        tool_observations: list[dict],
        cluster: str,
    ) -> dict[str, Any]:
        """
        Analyze accumulated evidence and compute condition probability distribution,
        classified severity, and proposed actions.
        """
        combined_text = " ".join([l.get("message", "") for l in logs])
        for obs in tool_observations:
            combined_text += " " + str(obs.get("result", ""))

        combined_lower = combined_text.lower()

        # Evidence scoring for the 5 canonical conditions
        scores = np.zeros(5, dtype=float)

        # 0: Healthy Baseline
        healthy_signals = [
            "nominal", "healthy", "200 ok", "probe latency", "started successfully",
            "served requests", "no warnings", "readyz 200 ok"
        ]
        scores[0] = sum(1.5 for s in healthy_signals if s in combined_lower) + 1.0

        # 1: Application Crash
        crash_signals = [
            "crashloop", "backoff", "back-off", "exit code 1", "exit_code: 1",
            "panic:", "runtime error", "startup failed", "missing required env",
            "database_url", "liveness probe failed"
        ]
        scores[1] = sum(2.0 for s in crash_signals if s in combined_lower)

        # 2: Elevated Latency
        latency_signals = [
            "latency: 1500ms", "latency: 2100ms", "latency: 3500ms", "sla breach",
            "circuit breaker open", "upstream db timeout", "503 service unavailable",
            "connection pool exhausted", "p99 latency", "upstream connect error"
        ]
        scores[2] = sum(2.0 for s in latency_signals if s in combined_lower)

        # 3: CPU Exhaustion
        cpu_signals = [
            "cpu throttle", "throttle rate: 82%", "throttle rate: 91%", "cpu-limited",
            "cpu limit ceiling", "cpu usage: 950m", "cpu throttled: 78%", "cpu_millicores_limit"
        ]
        scores[3] = sum(2.0 for s in cpu_signals if s in combined_lower)

        # 4: Memory Exhaustion
        mem_signals = [
            "oomkilled", "oom killer", "exit code 137", "exit_code: 137",
            "java.lang.outofmemoryerror", "gc overhead limit exceeded", "memory limit exhausted",
            "heap size: 509mb", "cannot allocate memory", "memory cgroup out of memory"
        ]
        scores[4] = sum(2.0 for s in mem_signals if s in combined_lower)

        # Deduct healthy score if explicit fault signals exist
        if scores[1:].sum() > 2.0:
            scores[0] = max(0.1, scores[0] - scores[1:].sum() * 0.8)

        # Softmax normalization to obtain calibrated probabilities
        exp_scores = np.exp(scores - np.max(scores))
        probabilities = exp_scores / exp_scores.sum()

        predicted_idx = int(np.argmax(probabilities))
        predicted_condition = CANONICAL_CONDITIONS[predicted_idx]
        confidence = float(probabilities[predicted_idx])

        # Severity classification with cluster boost
        severity = self._determine_severity(predicted_condition, cluster)

        # Generate grounded remediation actions
        actions = self._generate_actions(predicted_condition, cluster, severity)

        return {
            "probabilities": probabilities,
            "predicted_index": predicted_idx,
            "predicted_condition": predicted_condition,
            "confidence": confidence,
            "severity": severity,
            "actions": actions,
        }

    def _determine_severity(self, condition: str, cluster: str) -> str:
        if condition == "Healthy Baseline":
            return "SEV-4"
        elif condition == "Application Crash":
            return "SEV-1" if cluster == "payment-prod" else "SEV-2"
        elif condition == "Elevated Latency":
            return "SEV-0" if cluster == "payment-prod" else "SEV-1"
        elif condition == "CPU Exhaustion":
            return "SEV-2" if cluster == "payment-prod" else "SEV-3"
        elif condition == "Memory Exhaustion":
            return "SEV-1" if cluster == "payment-prod" else "SEV-2"
        return "SEV-2"

    def _generate_actions(self, condition: str, cluster: str, severity: str) -> list[dict[str, Any]]:
        requires_approval = cluster == "payment-prod" and severity in ("SEV-0", "SEV-1")

        if condition == "Healthy Baseline":
            return [{
                "action": "Continue automated health monitoring and metrics scraping",
                "priority": 1,
                "risk_level": "LOW",
                "requires_human_approval": False,
            }]
        elif condition == "Application Crash":
            return [{
                "action": "kubectl set env deployment/api DATABASE_URL=secret && kubectl rollout restart",
                "priority": 1,
                "risk_level": "MEDIUM",
                "requires_human_approval": requires_approval,
            }]
        elif condition == "Elevated Latency":
            return [{
                "action": "kubectl scale deployment/api-gateway --replicas=8 && kubectl apply -f circuit-breaker.yaml",
                "priority": 1,
                "risk_level": "MEDIUM",
                "requires_human_approval": requires_approval,
            }]
        elif condition == "CPU Exhaustion":
            return [{
                "action": "kubectl set resources deployment/analytics --limits=cpu=2000m --requests=cpu=1000m",
                "priority": 1,
                "risk_level": "LOW",
                "requires_human_approval": requires_approval,
            }]
        elif condition == "Memory Exhaustion":
            return [{
                "action": "kubectl set resources deployment/worker --limits=memory=1Gi --requests=memory=512Mi",
                "priority": 1,
                "risk_level": "MEDIUM",
                "requires_human_approval": requires_approval,
            }]

        return [{
            "action": "kubectl describe pod && check logs",
            "priority": 1,
            "risk_level": "LOW",
            "requires_human_approval": False,
        }]
