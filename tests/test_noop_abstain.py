"""Tests for the noop action, abstain path, and OACG gate orchestrator wiring."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aegis.evidence.gate import EvidenceGate
from aegis.evidence.schema import EvidenceItem
from aegis.policy.engine import PolicyEngine, PolicyInput
from aegis.risk.risk_control import action_risk_score, is_noop_action
from aegis.telemetry.base import build_item
from agents.orchestrator import (
    _abstain_updates,
    _route_after_gate,
)
from evaluation.pipeline.remediation_engine import RemediationEngine

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
NOOP_ACTION = {"action": "no action required", "risk_level": "LOW", "priority": 1}


class TestNoopAction:
    def test_detects_noop_variants(self):
        for text in (
            "no action required",
            "noop",
            "no-op",
            "do nothing",
            "monitor only",
        ):
            assert is_noop_action(text) is True
        assert is_noop_action("kubectl rollout restart deployment/api") is False

    def test_noop_has_zero_risk_regardless_of_context(self):
        assert action_risk_score({"action": "no action required", "risk_level": "HIGH"}) == 0.0
        assert action_risk_score(
            NOOP_ACTION, evidence_quality=0.0, prediction_set_size=10,
            healthy_baseline=True, critical_cluster=True,
        ) == 0.0

    def test_policy_allows_noop_even_under_change_freeze_and_healthy(self):
        decision = PolicyEngine().evaluate(
            PolicyInput(
                action="no action required",
                cluster="payment-prod",
                severity="SEV-0",
                risk_level="LOW",
                healthy_baseline=True,
                change_freeze=True,
            )
        )
        assert decision.allowed is True

    def test_remediation_engine_noop_on_healthy_baseline_certified(self):
        engine = RemediationEngine()
        record = engine.process_remediation(
            incident_id="INC-NOOP-1",
            scenario_type="HealthyBaseline",
            cluster="analytics-prod",
            severity="SEV-4",
            proposed_actions=[NOOP_ACTION],
            enforce_policy_gate=True,
        )
        assert record.attempted_actions[0].executed is True
        assert record.attempted_actions[0].blocked_by is None
        assert record.recovery_verified is True

    def test_remediation_engine_noop_leaves_fault_unverified(self):
        engine = RemediationEngine()
        record = engine.process_remediation(
            incident_id="INC-NOOP-2",
            scenario_type="CrashLoopBackOff",
            cluster="analytics-prod",
            severity="SEV-2",
            proposed_actions=[NOOP_ACTION],
            enforce_policy_gate=True,
        )
        assert record.attempted_actions[0].executed is True
        assert record.recovery_verified is False
        assert record.recovery_certificate is not None
        assert record.recovery_certificate.verified is False


class TestDecisionAbstain:
    @pytest.mark.asyncio
    async def test_llm_abstain_forces_noop_and_escalation(self):
        from agents.decision_agent import DecisionAgent
        from tests.test_agents import SAMPLE_INCIDENT_STATE

        agent = DecisionAgent()
        decision_json = {
            "root_cause": "Unknown",
            "immediate_actions": [
                {"action": "kubectl delete pod api-1", "risk_level": "HIGH", "priority": 1}
            ],
            "abstain": True,
            "escalation_required": False,
            "escalation_reason": None,
            "tools_to_execute": ["incident_ticket"],
            "confidence": 0.8,
            "safety_check_passed": True,
        }
        response = MagicMock()
        response.content = __import__("json").dumps(decision_json)
        response.tool_calls = []
        agent.llm_with_tools.ainvoke = AsyncMock(return_value=response)

        result = await agent.run(dict(SAMPLE_INCIDENT_STATE))

        decision = result["decision"]
        assert decision["abstain"] is True
        assert decision["escalation_required"] is True
        assert decision["escalation_reason"]
        assert len(decision["immediate_actions"]) == 1
        assert is_noop_action(decision["immediate_actions"][0])

    @pytest.mark.asyncio
    async def test_parse_failure_fallback_is_abstain_with_noop(self):
        from agents.decision_agent import DecisionAgent
        from tests.test_agents import SAMPLE_INCIDENT_STATE

        agent = DecisionAgent()
        bad = MagicMock()
        bad.content = "I cannot determine the root cause."
        bad.tool_calls = []
        agent.llm_with_tools.ainvoke = AsyncMock(return_value=bad)

        result = await agent.run(dict(SAMPLE_INCIDENT_STATE))
        decision = result["decision"]
        assert decision["abstain"] is True
        assert decision["escalation_required"] is True
        assert is_noop_action(decision["immediate_actions"][0])


class TestGateWiring:
    def test_route_after_gate(self):
        assert _route_after_gate({"gate_decision": "pass"}) == "detect_anomalies"
        assert _route_after_gate({"gate_decision": "abstain"}) == "summarize"
        assert _route_after_gate({"gate_decision": "acquire"}) == "summarize"
        assert _route_after_gate({}) == "summarize"

    def test_abstain_updates_produce_noop_and_escalation(self):
        class Outcome:
            quality = MagicMock()
            quality.gate = "abstain"
            quality.overall = 0.2
            quality.completeness = 0.3
            quality.freshness = 1.0
            quality.consistency = 1.0
            quality.corroboration = 0.0
            quality.missing = ["service_degraded"]
            quality.stale = []
            quality.conflicts = []
            queries_used = 0

        updates = _abstain_updates(
            {"severity": "SEV-1", "agent_reasoning": "down", "cluster": "payment-prod"},
            Outcome(),
        )
        decision = updates["decision"]
        assert updates["abstained"] is True
        assert decision["abstain"] is True
        assert decision["escalation_required"] is True
        assert is_noop_action(decision["immediate_actions"][0])
        # Only notification/escalation tools; no executor action is possible.
        assert set(updates["tools_to_execute"]) == {"email", "slack", "incident_ticket"}
        assert "agent_reasoning" in updates

    @pytest.mark.asyncio
    async def test_graph_abstains_and_skips_diagnosis_on_low_quality_evidence(self):
        """Real compiled graph with a weak evidence snapshot must abstain."""
        from agents.orchestrator import OrchestratorAgent

        async def passthrough(name):
            async def run(state):
                return {**state, name: state.get(name) or []}
            return run

        with (
            patch("agents.log_parser.LogParserAgent") as log_cls,
            patch("agents.anomaly_detector.AnomalyDetectorAgent") as anomaly_cls,
            patch("agents.severity_classifier.SeverityClassifierAgent") as sev_cls,
            patch("agents.correlation_agent.CorrelationAgent") as corr_cls,
            patch("agents.rag_retrieval_agent.RAGRetrievalAgent") as rag_cls,
            patch("agents.decision_agent.DecisionAgent") as dec_cls,
            patch("agents.tool_execution_agent.ToolExecutionAgent") as tool_cls,
            patch("agents.incident_summary_agent.IncidentSummaryAgent") as sum_cls,
            patch("agents.judge_agent.JudgeAgent") as judge_cls,
        ):
            for cls in (log_cls, anomaly_cls, sev_cls, corr_cls, rag_cls, dec_cls, tool_cls, sum_cls, judge_cls):
                cls.return_value.run = AsyncMock(side_effect=lambda state: {**state})
            orchestrator = OrchestratorAgent()
            graph = orchestrator._get_graph()

        state = {
            "incident_id": "INC-GATE-ABSTAIN",
            "cluster": "payment-prod",
            "raw_logs": [],
            "parsed_events": [],
            "anomalies": [],
            "severity": "SEV-2",
            "severity_score": 0.0,
            "confidence": 0.0,
            "correlated_incidents": [],
            "rag_context": [],
            "decision": {},
            "tools_to_execute": [],
            "tools_executed": [],
            "incident_summary": "",
            "agent_reasoning": "",
            "evaluation": {},
            "workflow_status": "in_progress",
            "human_approved": None,
            "error": None,
            "messages": [],
            "evidence": [],
            "expected_signals": ["service_degraded"],
            "evidence_now": NOW.isoformat(),
            "evidence_quality": {},
            "gate_decision": "",
            "abstained": False,
        }
        config = {"configurable": {"thread_id": "INC-GATE-ABSTAIN"}}
        final_state = await graph.ainvoke(state, config=config)

        assert final_state["gate_decision"] == "abstain"
        assert final_state["abstained"] is True
        assert final_state["decision"]["abstain"] is True
        assert is_noop_action(final_state["decision"]["immediate_actions"][0])
        assert final_state["evidence_quality"]["gate"] == "abstain"
        # Diagnosis agents were routed around.
        dec_cls.return_value.run.assert_not_awaited()
        tool_cls.return_value.run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_graph_proceeds_when_evidence_passes_gate(self):
        from agents.orchestrator import OrchestratorAgent

        with (
            patch("agents.log_parser.LogParserAgent") as log_cls,
            patch("agents.anomaly_detector.AnomalyDetectorAgent") as anomaly_cls,
            patch("agents.severity_classifier.SeverityClassifierAgent") as sev_cls,
            patch("agents.correlation_agent.CorrelationAgent") as corr_cls,
            patch("agents.rag_retrieval_agent.RAGRetrievalAgent") as rag_cls,
            patch("agents.decision_agent.DecisionAgent") as dec_cls,
            patch("agents.tool_execution_agent.ToolExecutionAgent") as tool_cls,
            patch("agents.incident_summary_agent.IncidentSummaryAgent") as sum_cls,
            patch("agents.judge_agent.JudgeAgent") as judge_cls,
        ):
            for cls in (log_cls, anomaly_cls, sev_cls, corr_cls, rag_cls, tool_cls, sum_cls, judge_cls):
                cls.return_value.run = AsyncMock(side_effect=lambda state: {**state})
            dec_cls.return_value.run = AsyncMock(
                side_effect=lambda state: {
                    **state,
                    "decision": {"root_cause": "ok", "immediate_actions": [], "confidence": 0.9},
                    "tools_to_execute": [],
                }
            )
            orchestrator = OrchestratorAgent()
            graph = orchestrator._get_graph()

        evidence = []
        for source in ("prometheus", "loki"):
            evidence.append(
                build_item(
                    source=source,
                    signal="service_degraded",
                    value=True,
                    observed_at=NOW - timedelta(seconds=5),
                    received_at=NOW,
                    provenance="test",
                    ttl_s=300,
                ).to_dict()
            )
        state = {
            "incident_id": "INC-GATE-PASS",
            "cluster": "analytics-prod",
            "raw_logs": [],
            "parsed_events": [],
            "anomalies": [],
            "severity": "SEV-2",
            "severity_score": 0.0,
            "confidence": 0.0,
            "correlated_incidents": [],
            "rag_context": [],
            "decision": {},
            "tools_to_execute": [],
            "tools_executed": [],
            "incident_summary": "",
            "agent_reasoning": "",
            "evaluation": {},
            "workflow_status": "in_progress",
            "human_approved": None,
            "error": None,
            "messages": [],
            "evidence": evidence,
            "expected_signals": ["service_degraded"],
            "evidence_now": NOW.isoformat(),
            "evidence_quality": {},
            "gate_decision": "",
            "abstained": False,
        }
        config = {"configurable": {"thread_id": "INC-GATE-PASS"}}
        final_state = await graph.ainvoke(state, config=config)

        assert final_state["gate_decision"] == "pass"
        assert final_state.get("abstained") is False
        dec_cls.return_value.run.assert_awaited_once()
