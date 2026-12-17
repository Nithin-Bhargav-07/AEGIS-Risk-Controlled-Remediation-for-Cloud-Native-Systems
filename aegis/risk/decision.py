"""The output of the risk controller for one proposed action."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RiskDecision:
    """
    Whether an action may be executed automatically, and why.

    Attributes:
        allowed: True only when the calibrated risk budget admits the action.
        risk_score: Monotone risk score of the action in ``[0, 1]``.
        risk_budget: The per-cluster ``ε`` the score was compared against.
        threshold: The calibrated score threshold for this budget.
        reason: Human-readable explanation for the audit log.
        requires_human: True when the action is blocked and should be escalated.
        action_id: Identifier of the proposed action, if known.
    """

    allowed: bool
    risk_score: float
    risk_budget: float
    threshold: float | None
    reason: str
    requires_human: bool = False
    action_id: str = ""
