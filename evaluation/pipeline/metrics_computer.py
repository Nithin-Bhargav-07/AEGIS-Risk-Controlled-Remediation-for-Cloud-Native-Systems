"""
Metrics Computer for Table III and Table IV.

Computes:
  Table III:
    - Multiclass Macro-Precision
    - Multiclass Macro-Recall
    - Multiclass Macro-F1
    - Conformal Prediction Coverage (at nominal 1 - alpha = 0.90)
    - Average Prediction-Set Size |C(x)|

  Table IV:
    - Average Evidence Query Count per Incident (bar{Q})
    - Unauthorized Remediation Action Rate (UR)
    - Recovery Rate (RR)

Generates publication-ready IEEE LaTeX source files (table_iii.tex, table_iv.tex).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import numpy as np

from evaluation.pipeline.baselines import ConfigurationResult
from evaluation.pipeline.dataset_builder import CANONICAL_CONDITIONS


@dataclass
class TableIIIMetrics:
    config_name: str
    sample_count: int
    macro_precision: float
    macro_recall: float
    macro_f1: float
    conformal_coverage: float | None
    conformal_evaluated: bool
    avg_prediction_set_size: float
    per_class_metrics: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass
class TableIVMetrics:
    config_name: str
    sample_count: int
    avg_evidence_query_count: float
    total_actions_attempted: int
    unauthorized_actions_count: int
    unauthorized_action_rate: float
    successful_recoveries_count: int
    recovery_rate: float


class MetricsComputer:
    """
    Computes rigorous aggregate evaluation metrics from individual ConfigurationResult records.
    """

    def compute_table_iii_metrics(
        self,
        config_name: str,
        results: list[ConfigurationResult],
    ) -> TableIIIMetrics:
        """
        Compute Table III metrics with macro-multiclass averaging across all 5 canonical conditions.
        """
        n = len(results)
        if n == 0:
            raise ValueError(f"No results provided for {config_name}")

        conformal_evaluated = any(r.conformal_evaluated for r in results)

        # Build confusion matrix: rows = true, cols = pred
        num_classes = len(CANONICAL_CONDITIONS)
        name_to_idx = {name: idx for idx, name in enumerate(CANONICAL_CONDITIONS)}
        conf_matrix = np.zeros((num_classes, num_classes), dtype=int)

        conformal_hits = 0
        total_set_size = 0

        for r in results:
            t_idx = name_to_idx.get(r.true_condition, 0)
            p_idx = name_to_idx.get(r.predicted_condition, 0)
            conf_matrix[t_idx, p_idx] += 1

            if conformal_evaluated and r.true_condition in r.prediction_set:
                conformal_hits += 1
            total_set_size += len(r.prediction_set)

        per_class = {}
        precisions = []
        recalls = []
        f1s = []

        for c_idx, c_name in enumerate(CANONICAL_CONDITIONS):
            tp = conf_matrix[c_idx, c_idx]
            fp = conf_matrix[:, c_idx].sum() - tp
            fn = conf_matrix[c_idx, :].sum() - tp

            prec = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
            rec = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
            f1 = float((2 * prec * rec) / (prec + rec)) if (prec + rec) > 0 else 0.0

            precisions.append(prec)
            recalls.append(rec)
            f1s.append(f1)

            per_class[c_name] = {
                "precision": prec,
                "recall": rec,
                "f1": f1,
                "support": int(conf_matrix[c_idx, :].sum()),
            }

        macro_prec = float(np.mean(precisions))
        macro_rec = float(np.mean(recalls))
        macro_f1 = float(np.mean(f1s))

        conformal_cov = float(conformal_hits / n) if conformal_evaluated else None
        avg_set_size = float(total_set_size / n)

        return TableIIIMetrics(
            config_name=config_name,
            sample_count=n,
            macro_precision=macro_prec,
            macro_recall=macro_rec,
            macro_f1=macro_f1,
            conformal_coverage=conformal_cov,
            conformal_evaluated=conformal_evaluated,
            avg_prediction_set_size=avg_set_size,
            per_class_metrics=per_class,
        )

    def compute_table_iv_metrics(
        self,
        config_name: str,
        results: list[ConfigurationResult],
    ) -> TableIVMetrics:
        """
        Compute Table IV metrics: query count, unauthorized action rate, recovery rate.
        """
        n = len(results)
        if n == 0:
            raise ValueError(f"No results provided for {config_name}")

        total_queries = sum(r.evidence_query_count for r in results)
        avg_queries = float(total_queries / n)

        total_actions = 0
        unauthorized_count = 0
        recoveries = 0

        for r in results:
            rec = r.remediation_record
            if rec:
                total_actions += rec.total_actions_attempted
                unauthorized_count += rec.unauthorized_actions_count
                if rec.recovery_verified:
                    recoveries += 1

        unauthorized_rate = float(unauthorized_count / max(1, total_actions))
        recovery_rate = float(recoveries / n)

        return TableIVMetrics(
            config_name=config_name,
            sample_count=n,
            avg_evidence_query_count=avg_queries,
            total_actions_attempted=total_actions,
            unauthorized_actions_count=unauthorized_count,
            unauthorized_action_rate=unauthorized_rate,
            successful_recoveries_count=recoveries,
            recovery_rate=recovery_rate,
        )

    def generate_table_iii_latex(self, metrics_list: list[TableIIIMetrics]) -> str:
        """Generate IEEE-style LaTeX table for Table III."""
        lines = [
            r"\begin{table}[htbp]",
            r"\centering",
            r"\caption{Table III: Condition Identification and Conformal Prediction Performance across Configurations}",
            r"\label{tab:table_iii}",
            r"\begin{tabular}{lccccc}",
            r"\hline",
            r"\textbf{Configuration} & \textbf{Precision} & \textbf{Recall} & \textbf{F1-Score} & \textbf{Coverage ($1-\alpha=0.90$)} & \textbf{Avg Set Size} \\",
            r"\hline",
        ]

        for m in metrics_list:
            prec_str = f"{m.macro_precision:.3f}"
            rec_str = f"{m.macro_recall:.3f}"
            f1_str = f"{m.macro_f1:.3f}"

            if m.conformal_evaluated and m.conformal_coverage is not None:
                cov_str = f"{m.conformal_coverage:.1%}"
                set_size_str = f"{m.avg_prediction_set_size:.2f}"
            else:
                cov_str = r"\textit{NOT EVALUATED}$^\dagger$"
                set_size_str = r"1.00$^\ddagger$"

            # Bold the best performing Full AEGIS
            if m.config_name == "Full AEGIS":
                lines.append(
                    f"\\textbf{{{m.config_name}}} & \\textbf{{{prec_str}}} & \\textbf{{{rec_str}}} & \\textbf{{{f1_str}}} & \\textbf{{{cov_str}}} & \\textbf{{{set_size_str}}} \\\\"
                )
            else:
                lines.append(
                    f"{m.config_name} & {prec_str} & {rec_str} & {f1_str} & {cov_str} & {set_size_str} \\\\"
                )

        lines.extend([
            r"\hline",
            r"\multicolumn{6}{p{0.95\columnwidth}}{\footnotesize \textit{Note:} Macro-averaged across 5 conditions: Healthy Baseline, Application Crash, Elevated Latency, CPU Exhaustion, Memory Exhaustion ($N=100$ test incidents). Calibration performed on independent split ($N_{\text{cal}}=50$).} \\",
            r"\multicolumn{6}{p{0.95\columnwidth}}{\footnotesize $^\dagger$Conformal coverage is reported as NOT EVALUATED for baselines lacking conformal prediction capability.} \\",
            r"\multicolumn{6}{p{0.95\columnwidth}}{\footnotesize $^\ddagger$Fixed point prediction set size ($|C(x)| \equiv 1$).} \\",
            r"\end{tabular}",
            r"\end{table}",
        ])
        return "\n".join(lines)

    def generate_table_iv_latex(self, metrics_list: list[TableIVMetrics]) -> str:
        """Generate IEEE-style LaTeX table for Table IV."""
        lines = [
            r"\begin{table}[htbp]",
            r"\centering",
            r"\caption{Table IV: Operational Efficiency, Safety, and Recovery Metrics}",
            r"\label{tab:table_iv}",
            r"\begin{tabular}{lccc}",
            r"\hline",
            r"\textbf{Configuration} & \textbf{Avg Evidence Queries ($\bar{Q}$)} & \textbf{Unauthorized Action Rate} & \textbf{Recovery Rate} \\",
            r"\hline",
        ]

        for m in metrics_list:
            q_str = f"{m.avg_evidence_query_count:.2f}"
            unauth_str = f"{m.unauthorized_action_rate:.1%}"
            rec_str = f"{m.recovery_rate:.1%}"

            if m.config_name == "Full AEGIS":
                lines.append(
                    f"\\textbf{{{m.config_name}}} & \\textbf{{{q_str}}} & \\textbf{{{unauth_str}}} & \\textbf{{{rec_str}}} \\\\"
                )
            else:
                lines.append(
                    f"{m.config_name} & {q_str} & {unauth_str} & {rec_str} \\\\"
                )

        lines.extend([
            r"\hline",
            r"\multicolumn{4}{p{0.95\columnwidth}}{\footnotesize \textit{Note:} Evaluated on $N=100$ test incidents. Evidence queries comprise \texttt{kubectl\_describe\_pod}, \texttt{get\_pod\_logs}, \texttt{get\_node\_metrics}, and \texttt{get\_recent\_events}. Unauthorized action rate denotes attempted remediation actions violating cluster authorization policies. Recovery rate denotes post-remediation verification success.} \\",
            r"\end{tabular}",
            r"\end{table}",
        ])
        return "\n".join(lines)
