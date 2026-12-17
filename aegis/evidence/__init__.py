"""Evidence plane: typed observations, provenance, quality gate, and acquisition."""
from aegis.evidence.acquisition import (
    AcquisitionBudget,
    AcquisitionPlan,
    QueryCandidate,
    select_queries,
)
from aegis.evidence.collectors import (
    DEFAULT_SLO_SIGNALS,
    DEFAULT_TRIAGE_SIGNALS,
    EvidencePlane,
    default_loki_queries,
    default_prometheus_queries,
    evidence_from_dicts,
    evidence_from_observations,
)
from aegis.evidence.degradation import CONDITIONS, apply_condition
from aegis.evidence.gate import EvidenceGate, GateOutcome
from aegis.evidence.quality import (
    DEFAULT_THRESHOLDS,
    EvidenceQuality,
    QualityThresholds,
    evaluate_quality,
)
from aegis.evidence.schema import EvidenceItem, EvidenceSet

__all__ = [
    "AcquisitionBudget",
    "AcquisitionPlan",
    "CONDITIONS",
    "DEFAULT_SLO_SIGNALS",
    "DEFAULT_THRESHOLDS",
    "DEFAULT_TRIAGE_SIGNALS",
    "EvidenceGate",
    "EvidenceItem",
    "EvidencePlane",
    "EvidenceQuality",
    "EvidenceSet",
    "GateOutcome",
    "QualityThresholds",
    "QueryCandidate",
    "apply_condition",
    "default_loki_queries",
    "default_prometheus_queries",
    "evaluate_quality",
    "evidence_from_dicts",
    "evidence_from_observations",
    "select_queries",
]
