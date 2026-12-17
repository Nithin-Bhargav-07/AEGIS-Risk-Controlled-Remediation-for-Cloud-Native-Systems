"""
Budgeted active evidence acquisition.

When the OACG gate returns ``acquire``, the system may spend a bounded part of
its evidence budget on additional observations. Each candidate query targets a
missing or weak signal and has a cost; the selector picks the query with the
highest value of information per unit cost

    q* = argmax_q  value(q) / (cost(q) + eps)

subject to the hard query and time budgets. No acquisition is attempted once a
budget is exhausted; the gate then must decide with the evidence it has.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AcquisitionBudget:
    """Hard limits on one incident's active acquisition."""

    max_queries: int = 3
    max_seconds: float = 15.0
    queries_used: int = 0
    seconds_used: float = 0.0

    @property
    def queries_remaining(self) -> int:
        return max(0, self.max_queries - self.queries_used)

    @property
    def seconds_remaining(self) -> float:
        return max(0.0, self.max_seconds - self.seconds_used)

    def can_spend(self, cost_s: float = 0.0) -> bool:
        return self.queries_remaining > 0 and cost_s <= self.seconds_remaining

    def spend(self, cost_s: float = 0.0) -> None:
        self.queries_used += 1
        self.seconds_used += max(0.0, float(cost_s))


@dataclass(frozen=True)
class QueryCandidate:
    """One available acquisition query."""

    name: str
    signal: str
    cost_s: float = 1.0
    expected_value: float = 1.0


@dataclass
class AcquisitionPlan:
    selected: list[QueryCandidate] = field(default_factory=list)
    skipped: list[QueryCandidate] = field(default_factory=list)


def signal_priorities(
    missing: list[str],
    *,
    weights: dict[str, float] | None = None,
    observed_counts: dict[str, int] | None = None,
) -> dict[str, float]:
    """
    Value of acquiring each missing signal.

    Missing signals are valued by their weight; signals with no corroboration
    (only one source) are valued as half-missing.
    """
    table = weights or {}
    counts = observed_counts or {}
    priorities: dict[str, float] = {}
    for signal in missing:
        priorities[signal] = float(table.get(signal, 1.0))
    for signal, count in counts.items():
        if signal not in priorities and count < 2:
            priorities[signal] = 0.5 * float(table.get(signal, 1.0))
    return priorities


def select_queries(
    candidates: list[QueryCandidate],
    *,
    missing: list[str],
    budget: AcquisitionBudget,
    weights: dict[str, float] | None = None,
    observed_counts: dict[str, int] | None = None,
) -> AcquisitionPlan:
    """Greedy value-of-information per unit cost under hard budgets."""
    priorities = signal_priorities(
        missing, weights=weights, observed_counts=observed_counts
    )
    plan = AcquisitionPlan()
    remaining = list(candidates)
    while remaining:
        best: QueryCandidate | None = None
        best_score = 0.0
        for candidate in remaining:
            if not budget.can_spend(candidate.cost_s):
                continue
            priority = priorities.get(candidate.signal, 0.0)
            if priority <= 0.0:
                continue
            gain = priority * max(candidate.expected_value, 0.0)
            score = gain / (max(candidate.cost_s, 0.0) + 1e-6)
            if score > best_score:
                best, best_score = candidate, score
        if best is None:
            break
        plan.selected.append(best)
        remaining.remove(best)
        budget.spend(best.cost_s)
    plan.skipped = remaining
    return plan
