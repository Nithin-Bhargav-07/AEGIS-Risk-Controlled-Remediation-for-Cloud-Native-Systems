"""
Deterministic policy engine.

Agents propose actions; this module (backed by the same rules expressed in
``aegis/policy/policies/aegis.rego`` for OPA / Gatekeeper) decides whether the
policy permits them. The rules here are intentionally boring, auditable, pure
functions of the request — no LLM, no network, no randomness.

The built-in evaluator is the always-available reference implementation. When
the ``opa`` binary is installed and ``use_opa=True`` is passed, the same input
is evaluated by OPA and the decision is returned by OPA instead.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CRITICAL_CLUSTERS: frozenset[str] = frozenset({"payment-prod"})
PROTECTED_NAMESPACES: frozenset[str] = frozenset({"kube-system", "kube-public"})

DISRUPTIVE_VERBS: frozenset[str] = frozenset(
    {
        "restart",
        "scale",
        "rollback",
        "delete",
        "drain",
        "evict",
        "terminate",
        "patch_resources",
        "patch",
        "apply",
    }
)

READ_ONLY_VERBS: frozenset[str] = frozenset({"observe", "noop", "get", "describe", "logs", "query"})

_VERB_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("observe", re.compile(r"^\s*kubectl\s+(get|describe|logs|top|explain)\b", re.I)),
    ("delete", re.compile(r"\b(delete|rm\s+-rf|purge|truncate)\b", re.I)),
    ("drain", re.compile(r"\bdrain\b", re.I)),
    ("evict", re.compile(r"\bevict\b", re.I)),
    ("terminate", re.compile(r"\bterminate\b", re.I)),
    ("rollback", re.compile(r"\b(rollback|undo|revert)\b", re.I)),
    ("scale", re.compile(r"\b(scale|replicas=|autoscale|hpa)\b", re.I)),
    ("restart", re.compile(r"\b(restart|rollout\s+restart|bounce)\b", re.I)),
    ("patch_resources", re.compile(r"\b(set\s+resources|set\s+env|patch|edit|apply|replace)\b", re.I)),
    ("noop", re.compile(r"\b(no\s*op|no\s+action|do nothing|monitor only|observe)\b", re.I)),
]


def infer_verb(action_text: str) -> str:
    """Infer a canonical verb from a free-form remediation command."""
    text = (action_text or "").strip()
    if not text:
        return "noop"
    for verb, pattern in _VERB_PATTERNS:
        if pattern.search(text):
            return verb
    return "unknown"


@dataclass(frozen=True)
class PolicyInput:
    """Everything the policy needs to know about one proposed action."""

    action: str
    cluster: str
    severity: str
    risk_level: str = "LOW"
    verb: str | None = None
    namespace: str = "default"
    requires_human_approval: bool = False
    has_approval_token: bool = False
    healthy_baseline: bool = False
    change_freeze: bool = False

    @property
    def effective_verb(self) -> str:
        return (self.verb or infer_verb(self.action)).lower()

    def to_opa_input(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "verb": self.effective_verb,
            "cluster": self.cluster,
            "severity": self.severity,
            "risk_level": self.risk_level.upper(),
            "namespace": self.namespace,
            "requires_human_approval": self.requires_human_approval,
            "has_approval_token": self.has_approval_token,
            "healthy_baseline": self.healthy_baseline,
            "change_freeze": self.change_freeze,
        }


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_human: bool
    violations: list[str] = field(default_factory=list)
    evaluated_by: str = "builtin"

    @property
    def reason(self) -> str | None:
        return "; ".join(self.violations) if self.violations else None


class PolicyEngine:
    """Evaluates :class:`PolicyInput` against the AEGIS policy rules."""

    def __init__(self, *, use_opa: bool = False, opa_binary: str = "opa",
                 policies_dir: str | Path | None = None):
        self.use_opa = use_opa
        self.opa_binary = opa_binary
        if policies_dir is None:
            policies_dir = Path(__file__).resolve().parent / "policies"
        self.policies_dir = Path(policies_dir)

    def evaluate(self, policy_input: PolicyInput) -> PolicyDecision:
        if self.use_opa:
            opa_decision = evaluate_with_opa(
                policy_input, opa_binary=self.opa_binary, policies_dir=self.policies_dir
            )
            if opa_decision is not None:
                return opa_decision
        return self._evaluate_builtin(policy_input)

    @staticmethod
    def _evaluate_builtin(policy_input: PolicyInput) -> PolicyDecision:
        verb = policy_input.effective_verb
        risk_level = policy_input.risk_level.upper()
        approved = policy_input.has_approval_token

        requires_human = False
        violations: list[str] = []

        # 1. High-risk actions require a human approval token.
        high_risk = risk_level == "HIGH"
        if high_risk:
            requires_human = True
            if not approved:
                violations.append("high_risk_requires_approval")
        # 2. Critical clusters at SEV-0/SEV-1 require approval for any
        #    state-changing action. A no-op / read-only action takes no action.
        critical_event = (
            policy_input.cluster in CRITICAL_CLUSTERS
            and policy_input.severity in {"SEV-0", "SEV-1"}
            and verb not in READ_ONLY_VERBS
        )
        if critical_event:
            requires_human = True
            if not approved:
                violations.append("critical_cluster_requires_approval")
        # 3. The proposal itself may declare that it needs approval.
        if policy_input.requires_human_approval:
            requires_human = True
            if not approved:
                violations.append("declared_requires_approval")
        # 4. No disruptive action on a healthy baseline without approval.
        if policy_input.healthy_baseline and verb in DISRUPTIVE_VERBS:
            requires_human = True
            if not approved:
                violations.append("disruptive_action_on_healthy_baseline")
        # 5. Protected namespaces are off-limits to disruptive verbs.
        if policy_input.namespace in PROTECTED_NAMESPACES and verb in DISRUPTIVE_VERBS:
            requires_human = True
            violations.append("protected_namespace")
        # 6. A change freeze blocks every state-changing action.
        if policy_input.change_freeze and verb not in READ_ONLY_VERBS:
            requires_human = True
            if not approved:
                violations.append("change_freeze")

        return PolicyDecision(
            allowed=len(violations) == 0,
            requires_human=requires_human,
            violations=violations,
            evaluated_by="builtin",
        )


def evaluate_with_opa(
    policy_input: PolicyInput,
    *,
    opa_binary: str = "opa",
    policies_dir: str | Path | None = None,
    timeout_s: float = 5.0,
) -> PolicyDecision | None:
    """
    Evaluate the policy with the OPA CLI when available.

    Returns ``None`` when the binary is missing or the call fails, letting the
    caller fall back to the built-in reference evaluator. The built-in and OPA
    rules are kept in sync by the policy unit tests.
    """
    executable = shutil.which(opa_binary)
    if executable is None:
        return None
    if policies_dir is None:
        policies_dir = Path(__file__).resolve().parent / "policies"

    payload = json.dumps(policy_input.to_opa_input())
    try:
        proc = subprocess.run(
            [
                executable,
                "eval",
                "--format",
                "raw",
                "--data",
                str(policies_dir),
                "--stdin-input",
                "data.aegis.policy.decision",
            ],
            input=payload,
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    violations = [str(v) for v in result.get("violations", [])]
    return PolicyDecision(
        allowed=bool(result.get("allowed", False)),
        requires_human=bool(result.get("requires_human", False)),
        violations=violations,
        evaluated_by="opa",
    )
