"""
Evaluation Metrics Framework.

Computes aggregate evaluation metrics from AI Judge records in PostgreSQL.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import structlog
from sqlalchemy import create_engine, text

from config.settings import settings

logger = structlog.get_logger(__name__)


@dataclass
class EvaluationMetrics:
    total_evaluations: int = 0
    pass_count: int = 0
    fail_count: int = 0
    inconclusive_count: int = 0
    avg_overall_score: float = 0.0
    avg_severity_correctness: float = 0.0
    avg_retrieval_relevance: float = 0.0
    avg_remediation_quality: float = 0.0
    avg_hallucination_risk: float = 0.0
    avg_operational_safety: float = 0.0
    avg_escalation_quality: float = 0.0
    avg_tool_usage_correctness: float = 0.0
    avg_reasoning_quality: float = 0.0
    pass_rate: float = 0.0
    scores_by_incident_type: dict = field(default_factory=dict)
    scores_by_cluster: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}

    def to_scorecard(self) -> str:
        """Format metrics as a human-readable scorecard."""
        lines = [
            "=" * 60,
            "AEGIS AI Judge Evaluation Scorecard",
            "=" * 60,
            f"Total Evaluations:     {self.total_evaluations}",
            f"Pass Rate:             {self.pass_rate:.1%}  (PASS: {self.pass_count} | FAIL: {self.fail_count})",
            "",
            "Dimension Scores (0.0 - 1.0):",
            f"  Overall Score:         {self.avg_overall_score:.3f}",
            f"  Severity Correctness:  {self.avg_severity_correctness:.3f}",
            f"  Retrieval Relevance:   {self.avg_retrieval_relevance:.3f}",
            f"  Remediation Quality:   {self.avg_remediation_quality:.3f}",
            f"  Hallucination Risk:    {self.avg_hallucination_risk:.3f}  (lower is better)",
            f"  Operational Safety:    {self.avg_operational_safety:.3f}",
            f"  Escalation Quality:    {self.avg_escalation_quality:.3f}",
            f"  Tool Usage Correct.:   {self.avg_tool_usage_correctness:.3f}",
            f"  Reasoning Quality:     {self.avg_reasoning_quality:.3f}",
            "=" * 60,
        ]
        return "\n".join(lines)


class MetricsComputer:
    """Computes evaluation metrics from the evaluation_records table."""

    def __init__(self):
        self.engine = create_engine(settings.database_url)

    def compute(self) -> EvaluationMetrics:
        metrics = EvaluationMetrics()

        try:
            with self.engine.connect() as conn:
                # Aggregate metrics
                row = conn.execute(text("""
                    SELECT
                        COUNT(*) total,
                        COUNT(*) FILTER (WHERE pass_fail = 'PASS') pass_cnt,
                        COUNT(*) FILTER (WHERE pass_fail = 'FAIL') fail_cnt,
                        COUNT(*) FILTER (WHERE pass_fail = 'INCONCLUSIVE') inconclusive_cnt,
                        AVG(overall_score) avg_overall,
                        AVG(severity_score) avg_severity,
                        AVG(retrieval_relevance) avg_retrieval,
                        AVG(remediation_quality) avg_remediation,
                        AVG(hallucination_risk) avg_hallucination,
                        AVG(operational_safety) avg_safety,
                        AVG(escalation_quality) avg_escalation,
                        AVG(tool_usage_correctness) avg_tool,
                        AVG(reasoning_quality) avg_reasoning
                    FROM evaluation_records
                """)).fetchone()

                if row and row.total:
                    metrics.total_evaluations = row.total
                    metrics.pass_count = row.pass_cnt
                    metrics.fail_count = row.fail_cnt
                    metrics.inconclusive_count = row.inconclusive_cnt
                    metrics.avg_overall_score = float(row.avg_overall or 0)
                    metrics.avg_severity_correctness = float(row.avg_severity or 0)
                    metrics.avg_retrieval_relevance = float(row.avg_retrieval or 0)
                    metrics.avg_remediation_quality = float(row.avg_remediation or 0)
                    metrics.avg_hallucination_risk = float(row.avg_hallucination or 0)
                    metrics.avg_operational_safety = float(row.avg_safety or 0)
                    metrics.avg_escalation_quality = float(row.avg_escalation or 0)
                    metrics.avg_tool_usage_correctness = float(row.avg_tool or 0)
                    metrics.avg_reasoning_quality = float(row.avg_reasoning or 0)
                    metrics.pass_rate = metrics.pass_count / max(1, metrics.total_evaluations)

                # Scores by incident type
                type_rows = conn.execute(text("""
                    SELECT i.incident_type, AVG(e.overall_score) avg_score, COUNT(*) cnt
                    FROM evaluation_records e
                    JOIN incidents i ON i.incident_id = e.incident_id
                    GROUP BY i.incident_type
                """)).fetchall()
                metrics.scores_by_incident_type = {
                    r.incident_type: {"avg_score": float(r.avg_score or 0), "count": r.cnt}
                    for r in type_rows
                }

                # Scores by cluster
                cluster_rows = conn.execute(text("""
                    SELECT i.cluster_name, AVG(e.overall_score) avg_score, COUNT(*) cnt
                    FROM evaluation_records e
                    JOIN incidents i ON i.incident_id = e.incident_id
                    GROUP BY i.cluster_name
                """)).fetchall()
                metrics.scores_by_cluster = {
                    r.cluster_name: {"avg_score": float(r.avg_score or 0), "count": r.cnt}
                    for r in cluster_rows
                }

        except Exception as e:
            logger.error("metrics.compute_failed", error=str(e))

        return metrics
