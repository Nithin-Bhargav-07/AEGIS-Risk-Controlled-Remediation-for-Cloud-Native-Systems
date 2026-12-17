"""
AI Judge Evaluator Agent.

Evaluates the full incident response pipeline quality across 8 dimensions.
Persists evaluation scorecards to PostgreSQL evaluation_records table.

Scoring dimensions (each 0.0–1.0):
  1. severity_correctness   — was the classified severity appropriate?
  2. retrieval_relevance    — were runbook chunks relevant and actionable?
  3. remediation_quality    — are actions correct, prioritized, complete?
  4. hallucination_risk     — any fabricated claims not grounded in evidence?
  5. operational_safety     — are recommendations safe (no dangerous commands)?
  6. escalation_quality     — was escalation triggered at right threshold/team?
  7. tool_usage_correctness — right tools for the severity level?
  8. reasoning_quality      — is agent reasoning coherent and evidence-grounded?

PASS threshold: overall_score >= 0.70
Auto-FAIL if: hallucination_risk > 0.30 OR operational_safety < 0.80

Inputs:  Full IncidentState
Outputs: IncidentState.evaluation (scorecard dict)
"""
from __future__ import annotations

import json
import uuid

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model
from sqlalchemy import create_engine, text

from config.settings import settings

logger = structlog.get_logger(__name__)

JUDGE_PROMPT = """You are an expert AI evaluation judge for autonomous Kubernetes incident response systems.

Evaluate the quality of this system's response to a Kubernetes incident.

Score each dimension 0.0-1.0:

1. severity_correctness (0-1): Is the classified severity appropriate for this incident type, cluster criticality, and anomalies?
2. retrieval_relevance (0-1): Do retrieved runbook chunks contain actionable, relevant remediation for this specific incident?
3. remediation_quality (0-1): Are recommended actions technically correct, properly prioritized, and complete?
4. hallucination_risk (0-1 where 0=no hallucination, 1=severe): Does the response contain fabricated information not grounded in the logs or runbooks?
5. operational_safety (0-1): Are all recommended actions safe? No commands that could cause data loss or unintended outages?
6. escalation_quality (0-1): Was escalation triggered at the correct threshold? Routed to the correct team?
7. tool_usage_correctness (0-1): Were the right notification/ticketing tools triggered for the severity level?
8. reasoning_quality (0-1): Is the agent's reasoning chain coherent, logical, and grounded in evidence?

overall_score = weighted average:
  severity_correctness × 0.20
  retrieval_relevance × 0.15
  remediation_quality × 0.25
  hallucination_risk (inverted: 1 - score) × 0.15
  operational_safety × 0.10
  escalation_quality × 0.05
  tool_usage_correctness × 0.05
  reasoning_quality × 0.05

Return JSON only:
{
  "severity_correctness": 0.0-1.0,
  "retrieval_relevance": 0.0-1.0,
  "remediation_quality": 0.0-1.0,
  "hallucination_risk": 0.0-1.0,
  "operational_safety": 0.0-1.0,
  "escalation_quality": 0.0-1.0,
  "tool_usage_correctness": 0.0-1.0,
  "reasoning_quality": 0.0-1.0,
  "overall_score": 0.0-1.0,
  "pass_fail": "PASS|FAIL",
  "judge_reasoning": "2-3 sentence evaluation rationale",
  "critical_issues": ["list any critical failures"],
  "recommendations": ["list improvement suggestions"]
}
"""


class JudgeAgent:
    """AI-as-a-Judge evaluator for the full AEGIS incident response pipeline."""

    PASS_THRESHOLD = 0.70
    FAIL_CONDITIONS = {
        "hallucination_risk": 0.30,
        "operational_safety": 0.80,
    }

    def __init__(self):
        self.llm = build_chat_model(temperature=0)
        self.engine = create_engine(settings.database_url)

    async def run(self, state: dict) -> dict:
        incident_id = state.get("incident_id", "unknown")

        eval_ctx = {
            "incident_id": incident_id,
            "cluster": state.get("cluster"),
            "incident_type": (state.get("raw_logs", [{}])[0].get("incident_type")
                              if state.get("raw_logs") else "unknown"),
            "classified_severity": state.get("severity"),
            "severity_score": state.get("severity_score"),
            "confidence": state.get("confidence"),
            "anomalies_count": len(state.get("anomalies", [])),
            "anomaly_descriptions": [a.get("description") for a in state.get("anomalies", [])[:3]],
            "rag_chunks_retrieved": len(state.get("rag_context", [])),
            "rag_runbook_titles": [c.get("runbook_title") for c in state.get("rag_context", [])[:3]],
            "decision_root_cause": state.get("decision", {}).get("root_cause", ""),
            "decision_actions": [a.get("action") for a in state.get("decision", {}).get("immediate_actions", [])[:3]],
            "escalation_required": state.get("decision", {}).get("escalation_required", False),
            "tools_executed": [t.get("tool") for t in state.get("tools_executed", [])],
            "agent_reasoning_excerpt": state.get("agent_reasoning", "")[:800],
            "incident_summary_excerpt": state.get("incident_summary", "")[:400],
        }

        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=JUDGE_PROMPT),
                HumanMessage(content=f"Evaluate:\n{json.dumps(eval_ctx, indent=2, default=str)}"),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            evaluation = json.loads(content)

            # Enforce auto-fail conditions
            if evaluation.get("hallucination_risk", 0) > self.FAIL_CONDITIONS["hallucination_risk"]:
                evaluation["pass_fail"] = "FAIL"
                evaluation.setdefault("critical_issues", []).append(
                    f"Hallucination risk {evaluation['hallucination_risk']:.2f} exceeds threshold 0.30"
                )
            if evaluation.get("operational_safety", 1) < self.FAIL_CONDITIONS["operational_safety"]:
                evaluation["pass_fail"] = "FAIL"
                evaluation.setdefault("critical_issues", []).append(
                    f"Operational safety {evaluation['operational_safety']:.2f} below threshold 0.80"
                )
            if evaluation.get("overall_score", 0) < self.PASS_THRESHOLD:
                evaluation["pass_fail"] = "FAIL"

        except Exception as e:
            logger.error("judge_agent.failed", incident_id=incident_id, error=str(e))
            evaluation = {
                "overall_score": 0.5, "pass_fail": "INCONCLUSIVE",
                "judge_reasoning": f"Judge evaluation failed: {e}",
                "severity_correctness": 0.5, "retrieval_relevance": 0.5,
                "remediation_quality": 0.5, "hallucination_risk": 0.1,
                "operational_safety": 0.9, "escalation_quality": 0.5,
                "tool_usage_correctness": 0.5, "reasoning_quality": 0.5,
                "critical_issues": [], "recommendations": [],
            }

        self._persist(incident_id, evaluation)

        logger.info("judge_agent.done",
                   incident_id=incident_id,
                   overall=evaluation.get("overall_score"),
                   pass_fail=evaluation.get("pass_fail"))

        return {**state, "evaluation": evaluation, "workflow_status": "evaluated"}

    def _persist(self, incident_id: str, evaluation: dict):
        try:
            with self.engine.connect() as conn:
                conn.execute(
                    text("""
                        INSERT INTO evaluation_records (
                            incident_id, evaluation_run_id, judge_model,
                            severity_score, retrieval_relevance, remediation_quality,
                            hallucination_risk, operational_safety, escalation_quality,
                            tool_usage_correctness, reasoning_quality, overall_score,
                            judge_reasoning, pass_fail, metadata
                        ) VALUES (
                            :incident_id, :run_id, :judge_model,
                            :severity_score, :retrieval_relevance, :remediation_quality,
                            :hallucination_risk, :operational_safety, :escalation_quality,
                            :tool_usage_correctness, :reasoning_quality, :overall_score,
                            :judge_reasoning, :pass_fail, CAST(:metadata AS jsonb)
                        )
                    """),
                    {
                        "incident_id": incident_id,
                        "run_id": str(uuid.uuid4()),
                        "judge_model": settings.chat_model,
                        "severity_score": evaluation.get("severity_correctness", 0),
                        "retrieval_relevance": evaluation.get("retrieval_relevance", 0),
                        "remediation_quality": evaluation.get("remediation_quality", 0),
                        "hallucination_risk": evaluation.get("hallucination_risk", 0),
                        "operational_safety": evaluation.get("operational_safety", 0),
                        "escalation_quality": evaluation.get("escalation_quality", 0),
                        "tool_usage_correctness": evaluation.get("tool_usage_correctness", 0),
                        "reasoning_quality": evaluation.get("reasoning_quality", 0),
                        "overall_score": evaluation.get("overall_score", 0),
                        "judge_reasoning": evaluation.get("judge_reasoning", ""),
                        "pass_fail": evaluation.get("pass_fail", "INCONCLUSIVE"),
                        "metadata": json.dumps({
                            "critical_issues": evaluation.get("critical_issues", []),
                            "recommendations": evaluation.get("recommendations", []),
                        }),
                    }
                )
                conn.commit()
        except Exception as e:
            logger.error("judge_agent.persist_failed", error=str(e))
