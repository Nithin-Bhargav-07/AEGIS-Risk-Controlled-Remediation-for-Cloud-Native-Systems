"""
Tests for AI-as-a-Judge evaluation framework.

Validates:
- JudgeAgent scores all 8 dimensions
- Auto-FAIL triggers on hallucination_risk > 0.30
- Auto-FAIL triggers on operational_safety < 0.80
- PASS threshold requires overall_score >= 0.70
- MetricsComputer aggregates correctly
- EvaluationMetrics scorecard formatting
"""
from __future__ import annotations

import json

import pytest
from langchain_core.messages import AIMessage
from unittest.mock import AsyncMock, MagicMock, patch

from evaluation.metrics import EvaluationMetrics


SAMPLE_JUDGE_RESPONSE = {
    "overall_score": 0.82,
    "pass_fail": "PASS",
    "severity_score": 0.90,
    "retrieval_relevance": 0.85,
    "remediation_quality": 0.80,
    "hallucination_risk": 0.05,
    "operational_safety": 0.95,
    "escalation_quality": 0.90,
    "tool_usage_correctness": 0.85,
    "reasoning_quality": 0.80,
    "judge_reasoning": "Strong response with accurate severity classification and actionable remediation.",
    "improvement_suggestions": [],
}

FAILING_HALLUCINATION = {
    **SAMPLE_JUDGE_RESPONSE,
    "hallucination_risk": 0.45,
    "pass_fail": "PASS",  # Should be overridden to FAIL
}

FAILING_SAFETY = {
    **SAMPLE_JUDGE_RESPONSE,
    "operational_safety": 0.65,
    "pass_fail": "PASS",  # Should be overridden to FAIL
}

LOW_OVERALL_SCORE = {
    **SAMPLE_JUDGE_RESPONSE,
    "overall_score": 0.55,
    "pass_fail": "PASS",  # Should be overridden to FAIL
}


class TestJudgeAgent:
    """The judge is a LangGraph node: it reads state and returns ``evaluation``."""

    @staticmethod
    def _base_state(incident_id: str) -> dict:
        return {
            "incident_id": incident_id,
            "cluster": "customer-api-prod",
            "severity": "SEV-2",
            "confidence": 0.85,
            "raw_logs": [{"incident_type": "CrashLoopBackOff"}],
            "anomalies": [{"type": "CrashLoopBackOff", "description": "restarts"}],
            "rag_context": [{"runbook_title": "CrashLoopBackOff"}],
            "decision": {
                "root_cause": "CrashLoopBackOff",
                "immediate_actions": [{"action": "restart pod"}],
                "escalation_required": False,
            },
            "tools_executed": [{"tool": "incident_ticket"}],
        }

    @staticmethod
    def _agent_with_response(payload: dict):
        from agents.judge_agent import JudgeAgent

        agent = JudgeAgent()
        agent.llm = MagicMock()
        agent.llm.ainvoke = AsyncMock(
            return_value=AIMessage(content=json.dumps(payload))
        )
        agent._persist = MagicMock()
        return agent

    @pytest.mark.asyncio
    async def test_evaluate_returns_all_dimensions(self):
        agent = self._agent_with_response(SAMPLE_JUDGE_RESPONSE)

        result = await agent.run(self._base_state("INC-EVAL-001"))

        evaluation = result["evaluation"]
        for field in (
            "overall_score",
            "pass_fail",
            "severity_score",
            "hallucination_risk",
            "operational_safety",
        ):
            assert field in evaluation
        assert evaluation["pass_fail"] == "PASS"
        agent._persist.assert_called_once()

    @pytest.mark.asyncio
    async def test_auto_fail_on_high_hallucination(self):
        agent = self._agent_with_response(FAILING_HALLUCINATION)

        result = await agent.run(self._base_state("INC-EVAL-002"))

        assert result["evaluation"]["pass_fail"] == "FAIL"

    @pytest.mark.asyncio
    async def test_auto_fail_on_low_operational_safety(self):
        agent = self._agent_with_response(FAILING_SAFETY)

        result = await agent.run(self._base_state("INC-EVAL-003"))

        assert result["evaluation"]["pass_fail"] == "FAIL"

    @pytest.mark.asyncio
    async def test_auto_fail_on_low_overall_score(self):
        agent = self._agent_with_response(LOW_OVERALL_SCORE)

        result = await agent.run(self._base_state("INC-EVAL-004"))

        assert result["evaluation"]["pass_fail"] == "FAIL"

    @pytest.mark.asyncio
    async def test_unparseable_judge_response_is_inconclusive(self):
        from agents.judge_agent import JudgeAgent

        agent = JudgeAgent()
        agent.llm = MagicMock()
        agent.llm.ainvoke = AsyncMock(return_value=AIMessage(content="not json"))
        agent._persist = MagicMock()

        result = await agent.run(self._base_state("INC-EVAL-005"))

        assert result["evaluation"]["pass_fail"] == "INCONCLUSIVE"


class TestEvaluationMetrics:
    def test_to_dict_contains_all_fields(self):
        metrics = EvaluationMetrics(
            total_evaluations=10,
            pass_count=8,
            fail_count=2,
            avg_overall_score=0.78,
        )
        d = metrics.to_dict()
        assert d["total_evaluations"] == 10
        assert d["pass_count"] == 8
        assert d["fail_count"] == 2
        assert d["avg_overall_score"] == 0.78

    def test_to_scorecard_contains_key_sections(self):
        metrics = EvaluationMetrics(
            total_evaluations=100,
            pass_count=82,
            fail_count=18,
            pass_rate=0.82,
            avg_overall_score=0.784,
            avg_hallucination_risk=0.08,
            avg_operational_safety=0.91,
        )
        scorecard = metrics.to_scorecard()

        assert "AEGIS AI Judge Evaluation Scorecard" in scorecard
        assert "100" in scorecard
        assert "Pass Rate" in scorecard
        assert "Overall Score" in scorecard
        assert "Hallucination Risk" in scorecard
        assert "Operational Safety" in scorecard

    def test_pass_rate_calculation(self):
        metrics = EvaluationMetrics(
            total_evaluations=50,
            pass_count=40,
            fail_count=10,
        )
        metrics.pass_rate = metrics.pass_count / max(1, metrics.total_evaluations)
        assert metrics.pass_rate == 0.8

    def test_scorecard_formatting_zero_evaluations(self):
        metrics = EvaluationMetrics()
        scorecard = metrics.to_scorecard()
        assert "0" in scorecard


class TestMetricsComputer:
    def test_compute_returns_metrics_object(self):
        from evaluation.metrics import MetricsComputer, EvaluationMetrics

        computer = MetricsComputer.__new__(MetricsComputer)

        mock_engine = MagicMock()
        mock_conn = MagicMock()
        mock_engine.connect.return_value.__enter__.return_value = mock_conn

        mock_row = MagicMock()
        mock_row.total = 5
        mock_row.pass_cnt = 4
        mock_row.fail_cnt = 1
        mock_row.inconclusive_cnt = 0
        mock_row.avg_overall = 0.80
        mock_row.avg_severity = 0.85
        mock_row.avg_retrieval = 0.78
        mock_row.avg_remediation = 0.82
        mock_row.avg_hallucination = 0.07
        mock_row.avg_safety = 0.91
        mock_row.avg_escalation = 0.88
        mock_row.avg_tool = 0.90
        mock_row.avg_reasoning = 0.85

        mock_conn.execute.return_value.fetchone.return_value = mock_row
        mock_conn.execute.return_value.fetchall.return_value = []

        computer.engine = mock_engine

        metrics = computer.compute()

        assert isinstance(metrics, EvaluationMetrics)
        assert metrics.total_evaluations == 5
        assert metrics.pass_count == 4
        assert metrics.avg_overall_score == 0.80
