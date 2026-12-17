"""
Digital-twin provisioner.

``SimulatedTwin`` is the offline environment model used in tests and on a
laptop without a kind cluster: it produces pre-incident baseline samples and
post-action shadow-traffic samples (error rate + latency) for a scenario and a
proposed action list, then hands them to the statistical verifier. It plays the
role of the *environment*, not the verifier.

In the full testbed the same interface is implemented by a kind-based
provisioner: create an ephemeral namespace, apply the action, run shadow
traffic, and collect the samples. The verifier (:mod:`aegis.twin.verify`) is
unchanged between the two.

Why a simulation model is still needed: without a real cluster there is no
other way to know what an action does. The keyword knowledge lives here in the
twin's fault model — explicitly a simulation assumption — instead of inside the
verification logic, which used to keyword-match the action string itself.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import numpy as np

from aegis.twin.slo import SLODefinition
from aegis.twin.verify import RecoveryCertificate, certify_recovery


@dataclass(frozen=True)
class FaultProfile:
    """Probability that a request fails and the median latency of the workload."""

    error_prob: float
    median_latency_ms: float
    sigma: float = 0.25


HEALTHY_PROFILE = FaultProfile(error_prob=0.001, median_latency_ms=120.0)
DEGRADED_BY_DISRUPTION = FaultProfile(error_prob=0.25, median_latency_ms=750.0)

FAULT_PROFILES: dict[str, FaultProfile] = {
    "HealthyBaseline": HEALTHY_PROFILE,
    "CrashLoopBackOff": FaultProfile(0.45, 260.0),
    "OOMKilled": FaultProfile(0.35, 300.0),
    "APILatencySpike": FaultProfile(0.06, 1800.0),
    "CPUThrottling": FaultProfile(0.10, 900.0),
    "DBTimeout": FaultProfile(0.25, 1200.0),
    "MemoryLeak": FaultProfile(0.15, 700.0),
    "DiskPressure": FaultProfile(0.12, 650.0),
    "PodEviction": FaultProfile(0.20, 450.0),
}
DEFAULT_FAULT_PROFILE = FaultProfile(0.15, 600.0)

# Simulation assumptions: action classes that address each fault in the twin.
EFFECTIVE_ACTION_TERMS: dict[str, tuple[str, ...]] = {
    "CrashLoopBackOff": ("env", "config", "rollback", "revert", "restart", "liveness", "probe"),
    "APILatencySpike": ("hpa", "scale", "circuit breaker", "pool", "replica", "database"),
    "CPUThrottling": ("cpu", "limit", "millicores", "hpa", "scale", "request"),
    "OOMKilled": ("memory", "limit", "heap", "vpa", "512mi", "1gi"),
    "DBTimeout": ("pool", "timeout", "connection", "database", "restart"),
    "MemoryLeak": ("restart", "memory", "limit", "rollback", "heap", "replica"),
    "DiskPressure": ("disk", "evict", "rollback", "cleanup", "limit", "scale"),
    "PodEviction": ("scale", "replica", "limit", "node", "requests"),
}
GENERIC_EFFECTIVE_TERMS: tuple[str, ...] = (
    "rollback", "revert", "restart", "scale", "config", "limit", "route", "dns", "secret",
)

_READ_ONLY_RE = re.compile(r"^\s*kubectl\s+(get|describe|logs|top|explain)\b", re.IGNORECASE)
_MUTATING_RE = re.compile(
    r"\b(restart|scale|rollback|revert|set\s+resources|set\s+env|patch|apply|edit|replace|"
    r"delete|drain|evict|terminate|replicas=|hpa|autoscale|cordon|uncordon)\b",
    re.IGNORECASE,
)
_DISRUPTIVE_RE = re.compile(
    r"\b(restart|scale|rollback|delete|drain|evict|terminate|patch|apply|edit|replace|"
    r"set\s+resources|set\s+env|replicas=)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TwinRun:
    incident_id: str
    action_id: str
    scenario_type: str
    certificate: RecoveryCertificate
    baseline_samples: list[dict[str, Any]]
    post_samples: list[dict[str, Any]]
    slo: SLODefinition
    effective_action: bool

    @property
    def verified(self) -> bool:
        return self.certificate.verified


def _sample_series(
    profile: FaultProfile, n_samples: int, rng: np.random.Generator
) -> list[dict[str, Any]]:
    errors = rng.random(n_samples) < profile.error_prob
    latencies = profile.median_latency_ms * rng.lognormal(
        mean=0.0, sigma=profile.sigma, size=n_samples
    )
    return [
        {"latency_ms": float(latencies[i]), "error": bool(errors[i])}
        for i in range(n_samples)
    ]


def _is_read_only(action_text: str) -> bool:
    text = (action_text or "").strip()
    if not text:
        return True
    return bool(_READ_ONLY_RE.search(text)) and not bool(_MUTATING_RE.search(text))


class SimulatedTwin:
    """Deterministic shadow environment used for offline digital-twin verification."""

    def __init__(
        self,
        *,
        slo: SLODefinition | None = None,
        n_samples: int = 500,
        alpha: float = 0.05,
        error_margin: float = 0.02,
        latency_margin_ms: float = 200.0,
        window_s: int = 300,
        seed: int = 0,
        n_bootstrap: int = 2000,
    ):
        self.slo = slo or SLODefinition()
        self.n_samples = int(n_samples)
        self.alpha = float(alpha)
        self.error_margin = float(error_margin)
        self.latency_margin_ms = float(latency_margin_ms)
        self.window_s = int(window_s)
        self.seed = int(seed)
        self.n_bootstrap = int(n_bootstrap)

    # ── Simulation model ───────────────────────────────────────────────

    @staticmethod
    def is_effective_action(scenario_type: str, actions: list[str]) -> bool:
        """Whether the simulated environment treats the action as addressing the fault."""
        texts = [str(a).strip() for a in actions if str(a).strip()]
        if not texts:
            return False

        if scenario_type == "HealthyBaseline":
            # On a healthy service the only effective "action" is not disrupting it.
            return not any(_DISRUPTIVE_RE.search(text) for text in texts)

        state_changing = [text for text in texts if not _is_read_only(text)]
        if not state_changing:
            return False

        combined = " ; ".join(state_changing).lower()
        terms = EFFECTIVE_ACTION_TERMS.get(scenario_type, GENERIC_EFFECTIVE_TERMS)
        return any(term in combined for term in terms)

    def post_profile(self, scenario_type: str, actions: list[str]) -> FaultProfile:
        texts = [str(a).strip() for a in actions if str(a).strip()]
        if scenario_type == "HealthyBaseline":
            disruptive = any(_DISRUPTIVE_RE.search(text) for text in texts)
            return DEGRADED_BY_DISRUPTION if disruptive else HEALTHY_PROFILE
        if self.is_effective_action(scenario_type, texts):
            return HEALTHY_PROFILE
        return FAULT_PROFILES.get(scenario_type, DEFAULT_FAULT_PROFILE)

    # ── Run ────────────────────────────────────────────────────────────

    def run(
        self,
        incident_id: str,
        scenario_type: str,
        actions: list[str],
        *,
        action_id: str = "act-001",
        seed: int | None = None,
    ) -> TwinRun:
        run_seed = self.seed if seed is None else int(seed)
        baseline_rng = np.random.default_rng(run_seed)
        post_rng = np.random.default_rng(run_seed + 10_000)

        baseline_samples = _sample_series(HEALTHY_PROFILE, self.n_samples, baseline_rng)
        fault_profile = self.post_profile(scenario_type, actions)
        post_samples = _sample_series(fault_profile, self.n_samples, post_rng)

        certificate = certify_recovery(
            incident_id=incident_id,
            action_id=action_id,
            baseline_samples=baseline_samples,
            post_samples=post_samples,
            slo=self.slo,
            error_margin=self.error_margin,
            latency_margin_ms=self.latency_margin_ms,
            alpha=self.alpha,
            window_s=self.window_s,
            n_bootstrap=self.n_bootstrap,
            seed=run_seed + 20_000,
        )
        return TwinRun(
            incident_id=incident_id,
            action_id=action_id,
            scenario_type=scenario_type,
            certificate=certificate,
            baseline_samples=baseline_samples,
            post_samples=post_samples,
            slo=self.slo,
            effective_action=self.is_effective_action(scenario_type, actions),
        )
