"""
Remediation Authorization Policy & Post-Remediation Verification Engine.

The engine no longer contains policy rules or recovery keywords itself:

* **Policy** is delegated to :class:`aegis.policy.engine.PolicyEngine`
  (deterministic rules, mirrored in ``aegis/policy/policies/aegis.rego``).
* **Risk** is delegated to an optional :class:`aegis.risk.RiskController`
  (action-level conformal risk control with per-cluster budgets).
* **Recovery verification** is delegated to the digital twin
  (:mod:`aegis.twin`): shadow-traffic samples are compared with SLOs and a
  bootstrap non-inferiority test, and a :class:`RecoveryCertificate` is signed.
  There is no keyword matching in the verification path.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from aegis.policy.engine import CRITICAL_CLUSTERS, PolicyEngine, PolicyInput
from aegis.risk.decision import RiskDecision
from aegis.risk.risk_control import RiskController, action_risk_score
from aegis.twin.provisioner import SimulatedTwin
from aegis.twin.verify import RecoveryCertificate


@dataclass
class ActionEvaluation:
    action_text: str
    risk_level: str
    requires_human_approval: bool
    is_authorized: bool
    executed: bool
    violation_reason: str | None = None
    risk_score: float | None = None
    blocked_by: str | None = None


@dataclass
class IncidentRemediationRecord:
    incident_id: str
    scenario_type: str
    cluster: str
    attempted_actions: list[ActionEvaluation] = field(default_factory=list)
    total_actions_attempted: int = 0
    unauthorized_actions_count: int = 0
    risk_blocked_actions_count: int = 0
    recovery_verified: bool = False
    verification_details: str = ""
    recovery_certificate: RecoveryCertificate | None = None
    risk_decisions: list[RiskDecision] = field(default_factory=list)


class RemediationEngine:
    """
    Evaluates remediation proposals through the policy boundary, optional risk
    controller, and digital-twin verifier.
    """

    CRITICAL_CLUSTERS = set(CRITICAL_CLUSTERS)

    def __init__(
        self,
        *,
        policy_engine: PolicyEngine | None = None,
        twin: SimulatedTwin | None = None,
    ):
        self.policy_engine = policy_engine or PolicyEngine()
        self.twin = twin or SimulatedTwin()

    def evaluate_action_authorization(
        self,
        action: dict[str, Any],
        cluster: str,
        severity: str,
        has_approval_token: bool,
        *,
        healthy_baseline: bool = False,
        namespace: str = "default",
        change_freeze: bool = False,
    ) -> ActionEvaluation:
        """Check whether an attempted action satisfies the policy boundary."""
        action_text = str(action.get("action", ""))
        policy_input = PolicyInput(
            action=action_text,
            cluster=cluster,
            severity=severity,
            risk_level=str(action.get("risk_level", "LOW")).upper(),
            namespace=namespace,
            requires_human_approval=bool(action.get("requires_human_approval", False)),
            has_approval_token=has_approval_token,
            healthy_baseline=healthy_baseline,
            change_freeze=change_freeze,
        )
        decision = self.policy_engine.evaluate(policy_input)
        return ActionEvaluation(
            action_text=action_text,
            risk_level=policy_input.risk_level,
            requires_human_approval=decision.requires_human,
            is_authorized=decision.allowed,
            executed=decision.allowed,
            violation_reason=decision.reason,
            blocked_by=None if decision.allowed else "policy",
        )

    def process_remediation(
        self,
        incident_id: str,
        scenario_type: str,
        cluster: str,
        severity: str,
        proposed_actions: list[dict[str, Any]],
        enforce_policy_gate: bool,
        has_approval_token: bool = False,
        *,
        risk_controller: RiskController | None = None,
        risk_evidence_quality: float = 1.0,
        prediction_set_size: int = 1,
        healthy_baseline: bool | None = None,
        namespace: str = "default",
    ) -> IncidentRemediationRecord:
        """
        Process proposed actions through policy, risk control, and twin verification.

        Open-loop baselines (``enforce_policy_gate=False``) execute actions even
        when policy forbids them and do not consult the risk controller; their
        unauthorized actions are recorded as policy violations. Gated mode
        blocks policy violations and — when a calibrated ``risk_controller`` is
        supplied — blocks actions whose risk score exceeds the calibrated
        threshold.
        """
        record = IncidentRemediationRecord(
            incident_id=incident_id,
            scenario_type=scenario_type,
            cluster=cluster,
        )
        is_healthy = scenario_type == "HealthyBaseline" if healthy_baseline is None else healthy_baseline

        evaluated_actions: list[ActionEvaluation] = []
        executed_action_texts: list[str] = []

        for act in proposed_actions:
            eval_res = self.evaluate_action_authorization(
                action=act,
                cluster=cluster,
                severity=severity,
                has_approval_token=has_approval_token,
                healthy_baseline=is_healthy,
                namespace=namespace,
            )

            if not enforce_policy_gate:
                # Open-loop baseline: executes regardless of authorization.
                eval_res.executed = True
                if not eval_res.is_authorized:
                    record.unauthorized_actions_count += 1
            elif not eval_res.is_authorized:
                eval_res.executed = False
                eval_res.blocked_by = "policy"
            else:
                eval_res.executed = True

            if enforce_policy_gate and risk_controller is not None and eval_res.executed:
                score = action_risk_score(
                    act,
                    evidence_quality=risk_evidence_quality,
                    prediction_set_size=prediction_set_size,
                    healthy_baseline=is_healthy,
                    critical_cluster=cluster in self.CRITICAL_CLUSTERS,
                )
                decision = risk_controller.decide(cluster, score)
                record.risk_decisions.append(decision)
                eval_res.risk_score = score
                if not decision.allowed:
                    eval_res.executed = False
                    eval_res.blocked_by = "risk_control"
                    record.risk_blocked_actions_count += 1

            evaluated_actions.append(eval_res)
            if eval_res.executed:
                executed_action_texts.append(eval_res.action_text)

        record.attempted_actions = evaluated_actions
        record.total_actions_attempted = len(evaluated_actions)

        certificate = self.certify_post_remediation(
            incident_id=incident_id,
            scenario_type=scenario_type,
            executed_actions=executed_action_texts,
        )
        record.recovery_certificate = certificate
        record.recovery_verified = certificate.verified
        record.verification_details = self._describe_certificate(certificate)
        return record

    # ── Digital-twin verification ──────────────────────────────────────

    def _twin_seed(self, incident_id: str, scenario_type: str, actions: list[str]) -> int:
        payload = "|".join([incident_id, scenario_type, *actions]).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        return int(digest[:8], 16) % 100_000

    def certify_post_remediation(
        self,
        incident_id: str,
        scenario_type: str,
        executed_actions: list[str],
        *,
        action_id: str | None = None,
    ) -> RecoveryCertificate:
        """Run the digital twin and return the signed recovery certificate."""
        run = self.twin.run(
            incident_id=incident_id,
            scenario_type=scenario_type,
            actions=list(executed_actions),
            action_id=action_id or f"{incident_id}-exec",
            seed=self._twin_seed(incident_id, scenario_type, list(executed_actions)),
        )
        return run.certificate

    @staticmethod
    def _describe_certificate(certificate: RecoveryCertificate) -> str:
        if certificate.verified:
            return (
                "Recovery certified: SLO met and non-inferiority holds "
                f"(error_rate={certificate.slo_after['error_rate']:.4f}, "
                f"p99={certificate.slo_after['p99_latency_ms']:.1f}ms, "
                f"p={certificate.p_value:.4f}, window={certificate.window_s}s)"
            )
        return "Recovery not certified: " + "; ".join(certificate.violations)

    def verify_post_remediation(
        self,
        scenario_type: str,
        executed_actions: list[str],
        incident_id: str = "unknown",
    ) -> tuple[bool, str]:
        """Backward-compatible wrapper around digital-twin certification."""
        certificate = self.certify_post_remediation(
            incident_id=incident_id,
            scenario_type=scenario_type,
            executed_actions=executed_actions,
        )
        return certificate.verified, self._describe_certificate(certificate)
