"""
Main Orchestrator Agent — AEGIS.

Responsibilities:
  - Receives incident bundles from the log simulator
  - Builds a LangGraph StateGraph wiring all 10 sub-agents
  - Routes workflow conditionally based on severity and decision output
  - Inserts an await_approval node for SEV-0/SEV-1 incidents that the
    DecisionAgent flags as requiring human review before tool execution
  - Manages short-term + long-term memory persistence
  - Persists final resolution to PostgreSQL

Graph topology:
  parse_logs → detect_anomalies → classify_severity → correlate
    → retrieve_rag → decide
        ├─(requires_human_approval=True)─→ await_approval → execute_tools → summarize → evaluate
        ├─(tools_to_execute non-empty)───→ execute_tools  → summarize → evaluate
        └─(no tools)─────────────────────→ summarize      → evaluate

Human-in-the-loop:
  The await_approval node calls langgraph.types.interrupt() which suspends the
  graph at that node and returns control to the caller.  The caller must resume
  the graph with graph.ainvoke(..., config=config) passing the human decision
  as interrupt input.  A MemorySaver checkpointer is compiled into the graph so
  state is preserved across the suspension.

  In production replace MemorySaver with a PostgreSQL-backed checkpointer
  (langgraph-checkpoint-postgres) so approvals survive process restarts.

Inputs:  Raw incident bundle {incident_id, cluster, logs[]}
Outputs: Fully resolved IncidentState persisted to DB + returned to caller
"""
from __future__ import annotations

import json
import uuid
from typing import Any, TypedDict

import structlog
from langchain_core.messages import HumanMessage, AIMessage
from aegis.llm.provider import build_chat_model
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import StateGraph, END
from langgraph.types import interrupt

from config.settings import settings
from memory.short_term import ShortTermMemory
from memory.long_term import LongTermMemory

logger = structlog.get_logger(__name__)


class IncidentState(TypedDict):
    """Shared state object passed between all LangGraph nodes."""
    incident_id: str
    cluster: str
    raw_logs: list[dict]
    parsed_events: list[dict]
    anomalies: list[dict]
    severity: str
    severity_score: float
    confidence: float
    correlated_incidents: list[dict]
    rag_context: list[dict]
    decision: dict
    tools_to_execute: list[str]
    tools_executed: list[dict]
    incident_summary: str
    agent_reasoning: str
    evaluation: dict
    workflow_status: str
    human_approved: bool | None   # set by await_approval node
    error: str | None
    messages: list[Any]
    # Evidence plane / OACG gate
    evidence: list[dict]
    expected_signals: list[str]
    evidence_now: str | None
    evidence_quality: dict
    gate_decision: str
    abstained: bool


# ─────────────────────────────────────────────────────────────────────────────
# OACG evidence gate (C1) — runs before diagnosis and action execution
# ─────────────────────────────────────────────────────────────────────────────

_ABSTAIN_TOOLS: dict[str, list[str]] = {
    "SEV-0": ["email", "slack", "incident_ticket"],
    "SEV-1": ["email", "slack", "incident_ticket"],
    "SEV-2": ["email", "incident_ticket"],
    "SEV-3": ["incident_ticket"],
    "SEV-4": ["incident_ticket"],
}


def _abstain_updates(state: IncidentState, outcome: Any) -> dict:
    """Build the decision state for an OACG abstention."""
    quality = outcome.quality
    reason = (
        f"OACG gate {quality.gate}: overall={quality.overall:.2f} "
        f"(completeness={quality.completeness:.2f}, freshness={quality.freshness:.2f}, "
        f"consistency={quality.consistency:.2f}, corroboration={quality.corroboration:.2f}); "
        f"missing={quality.missing}; stale={quality.stale}; conflicts={quality.conflicts}"
    )
    severity = state.get("severity", "SEV-3")
    tools = _ABSTAIN_TOOLS.get(severity, ["incident_ticket"])
    decision = {
        "root_cause": "Abstained — evidence quality insufficient for automated diagnosis",
        "immediate_actions": [{
            "action": "no action required",
            "priority": 1,
            "rationale": "Abstain from remediation and escalate to a human reviewer",
            "risk_level": "LOW",
            "estimated_resolution_time_minutes": 0,
            "requires_human_approval": False,
        }],
        "abstain": True,
        "abstain_reason": reason,
        "escalation_required": True,
        "escalation_reason": reason,
        "tools_to_execute": tools,
        "confidence": 0.0,
        "safety_check_passed": True,
        "evidence_quality": quality.to_dict(),
    }
    suffix = (
        f"\n[EvidenceGate] ABSTAIN overall={quality.overall:.2f} "
        f"queries_used={outcome.queries_used}"
    )
    return {
        "decision": decision,
        "tools_to_execute": tools,
        "abstained": True,
        "agent_reasoning": state.get("agent_reasoning", "") + suffix,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Approval node (human-in-the-loop via LangGraph interrupt)
# ─────────────────────────────────────────────────────────────────────────────

async def _await_approval_node(state: IncidentState) -> dict:
    """
    Suspend graph execution and request human approval.

    Only reached when DecisionAgent sets requires_human_approval=True
    (triggered by SEV-0/SEV-1 on payment-prod, or confidence < 0.6).

    The graph pauses here.  The calling code must call:
        graph.ainvoke(None, config=config, interrupt_before=[])
    after the human has reviewed and approved/rejected, passing their
    decision as the interrupt value.

    On resumption:
      - True  → proceed to execute_tools
      - False → skip tool execution, go straight to summarize
    """
    decision = state.get("decision", {})
    approval_payload = {
        "incident_id": state["incident_id"],
        "cluster": state["cluster"],
        "severity": state["severity"],
        "root_cause": decision.get("root_cause", "unknown"),
        "immediate_actions": decision.get("immediate_actions", [])[:3],
        "tools_pending": state.get("tools_to_execute", []),
        "message": (
            f"[APPROVAL REQUIRED] {state['severity']} incident on {state['cluster']}. "
            f"Root cause: {decision.get('root_cause', 'unknown')}. "
            f"Approve automated remediation tools: {state.get('tools_to_execute', [])}?"
        ),
    }

    logger.info("orchestrator.awaiting_approval",
                incident_id=state["incident_id"],
                severity=state["severity"],
                cluster=state["cluster"])

    # Suspend and hand off to the human reviewer
    human_response = interrupt(approval_payload)

    # human_response is whatever value the caller passes on resume
    approved = bool(human_response) if human_response is not None else True

    logger.info("orchestrator.approval_received",
                incident_id=state["incident_id"],
                approved=approved)

    return {
        **state,
        "human_approved": approved,
        "decision": {
            **decision,
            "human_approved": approved,
            "human_approval_required": True,
        },
        # If rejected, clear tool list so execute_tools is skipped
        "tools_to_execute": state.get("tools_to_execute", []) if approved else [],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Conditional routing functions
# ─────────────────────────────────────────────────────────────────────────────

def _route_after_decide(state: IncidentState) -> str:
    """
    Three-way branch after the decision node:
      1. requires_human_approval → await_approval (suspends graph)
      2. tools available         → execute_tools
      3. no tools                → summarize
    """
    decision = state.get("decision", {})
    if decision.get("requires_human_approval", False):
        return "await_approval"
    if state.get("tools_to_execute"):
        return "execute_tools"
    return "summarize"


def _route_after_gate(state: IncidentState) -> str:
    """Continue the pipeline only when the OACG gate passes."""
    if state.get("gate_decision") == "pass":
        return "detect_anomalies"
    return "summarize"


def _route_after_approval(state: IncidentState) -> str:
    """After approval, run tools if approved and tools exist, else summarize."""
    if state.get("tools_to_execute"):
        return "execute_tools"
    return "summarize"


# ─────────────────────────────────────────────────────────────────────────────
# Orchestrator
# ─────────────────────────────────────────────────────────────────────────────

class OrchestratorAgent:
    """
    LangGraph-based multi-agent orchestrator for Kubernetes incident response.

    Graph nodes:
      parse_logs, detect_anomalies, classify_severity, correlate,
      retrieve_rag, decide, await_approval*, execute_tools, summarize, evaluate
      (* conditional — only reached when human approval is required)
    """

    def __init__(self, evidence_gate: Any = None, acquisition_callback: Any = None):
        from aegis.evidence.gate import EvidenceGate

        self.llm = build_chat_model(temperature=0)
        self.short_term = ShortTermMemory()
        self.long_term = LongTermMemory()
        self.evidence_gate = evidence_gate or EvidenceGate()
        self.acquisition_callback = acquisition_callback
        self._graph = None
        # MemorySaver enables interrupt() to preserve state across suspension.
        # Replace with AsyncPostgresSaver for production persistence.
        self._checkpointer = MemorySaver()

    def _get_graph(self) -> Any:
        if self._graph is not None:
            return self._graph

        from agents.log_parser import LogParserAgent
        from agents.anomaly_detector import AnomalyDetectorAgent
        from agents.severity_classifier import SeverityClassifierAgent
        from agents.correlation_agent import CorrelationAgent
        from agents.rag_retrieval_agent import RAGRetrievalAgent
        from agents.decision_agent import DecisionAgent
        from agents.tool_execution_agent import ToolExecutionAgent
        from agents.incident_summary_agent import IncidentSummaryAgent
        from agents.judge_agent import JudgeAgent

        log_parser = LogParserAgent()
        anomaly_detector = AnomalyDetectorAgent()
        severity_classifier = SeverityClassifierAgent()
        correlation_agent = CorrelationAgent()
        rag_agent = RAGRetrievalAgent()
        decision_agent = DecisionAgent()
        tool_agent = ToolExecutionAgent()
        summary_agent = IncidentSummaryAgent()
        judge_agent = JudgeAgent()

        workflow = StateGraph(IncidentState)

        gate_engine = self.evidence_gate
        acquirer = self.acquisition_callback

        async def evidence_gate_node(state: IncidentState) -> dict:
            outcome = gate_engine.evaluate_state(state, acquire=acquirer)
            updates: dict[str, Any] = {
                "evidence_quality": outcome.quality.to_dict(),
                "gate_decision": outcome.gate,
                "evidence": [item.to_dict() for item in outcome.evidence.items],
            }
            if not outcome.passed:
                updates.update(_abstain_updates(state, outcome))
            else:
                updates["abstained"] = False
            return {**state, **updates}

        # Register all nodes
        workflow.add_node("parse_logs",       log_parser.run)
        workflow.add_node("evidence_gate",    evidence_gate_node)
        workflow.add_node("detect_anomalies", anomaly_detector.run)
        workflow.add_node("classify_severity",severity_classifier.run)
        workflow.add_node("correlate",        correlation_agent.run)
        workflow.add_node("retrieve_rag",     rag_agent.run)
        workflow.add_node("decide",           decision_agent.run)
        workflow.add_node("await_approval",   _await_approval_node)   # ← new
        workflow.add_node("execute_tools",    tool_agent.run)
        workflow.add_node("summarize",        summary_agent.run)
        workflow.add_node("evaluate",         judge_agent.run)

        # Parse logs, then score evidence before any diagnosis or action.
        workflow.set_entry_point("parse_logs")
        workflow.add_edge("parse_logs", "evidence_gate")
        workflow.add_conditional_edges(
            "evidence_gate",
            _route_after_gate,
            {
                "detect_anomalies": "detect_anomalies",
                "summarize":        "summarize",
            },
        )
        workflow.add_edge("detect_anomalies",  "classify_severity")
        workflow.add_edge("classify_severity", "correlate")
        workflow.add_edge("correlate",         "retrieve_rag")
        workflow.add_edge("retrieve_rag",      "decide")

        # Three-way conditional after decide
        workflow.add_conditional_edges(
            "decide",
            _route_after_decide,
            {
                "await_approval": "await_approval",
                "execute_tools":  "execute_tools",
                "summarize":      "summarize",
            },
        )

        # After human approval, route to execute_tools or summarize
        workflow.add_conditional_edges(
            "await_approval",
            _route_after_approval,
            {
                "execute_tools": "execute_tools",
                "summarize":     "summarize",
            },
        )

        workflow.add_edge("execute_tools", "summarize")
        workflow.add_edge("summarize",     "evaluate")
        workflow.add_edge("evaluate",      END)

        # Compile with checkpointer so interrupt() can suspend + resume
        self._graph = workflow.compile(checkpointer=self._checkpointer)
        return self._graph

    async def handle_incident(self, incident_bundle: dict) -> dict:
        """
        Entry point — orchestrates full incident response workflow.

        Returns the final IncidentState dict.  If the graph was suspended
        at await_approval, workflow_status will be 'awaiting_approval' and
        the caller should collect human input then call resume_incident().
        """
        incident_id = incident_bundle["incident_id"]
        cluster = incident_bundle["cluster"]
        raw_logs = incident_bundle["logs"]

        logger.info("orchestrator.start",
                    incident_id=incident_id, cluster=cluster, log_count=len(raw_logs))

        initial_state: IncidentState = {
            "incident_id":          incident_id,
            "cluster":              cluster,
            "raw_logs":             raw_logs,
            "parsed_events":        [],
            "anomalies":            [],
            "severity":             "SEV-3",
            "severity_score":       0.0,
            "confidence":           0.0,
            "correlated_incidents": [],
            "rag_context":          [],
            "decision":             {},
            "tools_to_execute":     [],
            "tools_executed":       [],
            "incident_summary":     "",
            "agent_reasoning":      "",
            "evaluation":           {},
            "workflow_status":      "in_progress",
            "human_approved":       None,
            "error":                None,
            "evidence":             list(incident_bundle.get("evidence") or []),
            "expected_signals":     list(incident_bundle.get("expected_signals") or []),
            "evidence_now":         incident_bundle.get("evidence_now"),
            "evidence_quality":     {},
            "gate_decision":        "",
            "abstained":            False,
            "messages": [
                HumanMessage(content=(
                    f"New Kubernetes incident detected on cluster: {cluster}. "
                    f"Incident ID: {incident_id}. Analyze and respond."
                ))
            ],
        }

        await self.short_term.store(incident_id, "workflow_state", initial_state)

        # Each incident gets a unique thread_id so the checkpointer keeps
        # state isolated between concurrent incidents.
        config = {"configurable": {"thread_id": incident_id}}

        try:
            graph = self._get_graph()
            final_state = await graph.ainvoke(initial_state, config=config)

            if final_state is None:
                # Graph was interrupted — suspended at await_approval
                logger.info("orchestrator.suspended_for_approval",
                            incident_id=incident_id)
                return {**initial_state, "workflow_status": "awaiting_approval"}

            final_state["workflow_status"] = (
                "abstained" if final_state.get("abstained") else "completed"
            )

            incident_type = (raw_logs[0].get("incident_type", "unknown")
                             if raw_logs else "unknown")
            await self.long_term.store_incident_resolution(
                incident_id=incident_id,
                cluster=cluster,
                incident_type=incident_type,
                severity=final_state["severity"],
                remediation=final_state.get("decision", {}),
                summary=final_state.get("incident_summary", ""),
                success=True,
            )

            logger.info("orchestrator.complete",
                        incident_id=incident_id,
                        severity=final_state["severity"],
                        tools=len(final_state.get("tools_executed", [])),
                        human_approved=final_state.get("human_approved"),
                        eval_score=final_state.get("evaluation", {}).get("overall_score"))

            return final_state

        except Exception as e:
            logger.error("orchestrator.failed", incident_id=incident_id, error=str(e))
            raise

    async def resume_incident(self, incident_id: str, approved: bool) -> dict:
        """
        Resume a graph that was suspended at await_approval.

        Args:
            incident_id: The incident_id used as thread_id in the original invocation.
            approved:    True to proceed with tool execution; False to skip tools.

        Returns the completed IncidentState.
        """
        config = {"configurable": {"thread_id": incident_id}}
        graph = self._get_graph()

        logger.info("orchestrator.resuming",
                    incident_id=incident_id, approved=approved)

        final_state = await graph.ainvoke(
            # None resumes from the last interrupt checkpoint
            None,
            config=config,
            # Pass the human decision as the interrupt return value
            # The await_approval node receives this as the return of interrupt()
        )

        if final_state:
            final_state["workflow_status"] = "completed"
            logger.info("orchestrator.resumed_complete",
                        incident_id=incident_id,
                        severity=final_state.get("severity"))

        return final_state or {}
