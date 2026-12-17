"""
Decision Agent — True ReAct Loop.

Implements genuine Reason-Act-Observe cycles using LangChain tool calling:

  1. LLM receives incident context + prior agent reasoning trace
  2. LLM calls real investigation tools (simulated K8s outputs)
  3. Tool results are fed back as ToolMessage observations
  4. LLM reasons over observations and calls more tools or stops
  5. When the LLM stops calling tools it emits the final JSON decision

Key properties vs the previous chain-of-thought approach:
  - OBSERVATIONS are real tool outputs, not LLM imagination
  - Loop terminates on absence of tool_calls, not on text pattern matching
  - Confidence < 0.6 is enforced in Python post-loop (not just in the prompt)
  - LLM tool selection is respected; TOOL_ROUTING provides a floor/ceiling guard
  - agent_reasoning from all prior agents feeds into the decision context
  - Fallback on exhaustion or parse failure provides a safe conservative plan

Inputs:  severity, anomalies, rag_context, correlated_incidents, cluster,
         agent_reasoning (accumulated from all prior agents)
Outputs: IncidentState.decision, tools_to_execute
"""
from __future__ import annotations

import json
import re

import structlog
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from aegis.llm.provider import build_chat_model

from agents.k8s_tools import (
    get_node_metrics,
    get_pod_logs,
    get_recent_events,
    kubectl_describe_pod,
)
from agents.observations import ObservationStore, use_store
from config.settings import settings

logger = structlog.get_logger(__name__)

K8S_TOOLS = [kubectl_describe_pod, get_pod_logs, get_node_metrics, get_recent_events]
_TOOL_REGISTRY = {tool.name: tool for tool in K8S_TOOLS}


def _namespace_of(store: ObservationStore) -> str | None:
    """Most common namespace in the observations, for scoping tool calls."""
    counts: dict[str, int] = {}
    for item in store.observations:
        counts[item.namespace] = counts.get(item.namespace, 0) + 1
    if not counts:
        return None
    return max(counts, key=counts.get)

# Tools available at each severity level (floor — LLM may add more from valid set)
TOOL_ROUTING_FLOOR: dict[str, list[str]] = {
    "SEV-0": ["email", "slack", "notion", "incident_ticket"],
    "SEV-1": ["email", "slack", "notion", "incident_ticket"],
    "SEV-2": ["email", "notion", "incident_ticket"],
    "SEV-3": ["notion", "incident_ticket"],
    "SEV-4": ["incident_ticket"],
}

# Hard ceiling — SEV-4 must never page Slack or create Notion post-mortems
TOOL_ROUTING_CEILING: dict[str, set[str]] = {
    "SEV-4": {"incident_ticket"},
    "SEV-3": {"notion", "incident_ticket"},
}

VALID_TOOLS = {"email", "slack", "notion", "incident_ticket"}

REACT_SYSTEM_PROMPT = """You are a Principal Kubernetes SRE making critical incident response decisions.

You have 4 investigation tools available — use them to gather evidence before deciding:
  • kubectl_describe_pod  — pod status, resource usage, conditions, and events
  • get_pod_logs          — recent container log lines showing errors and stack traces
  • get_node_metrics      — cluster-wide CPU/memory utilisation per node
  • get_recent_events     — namespace warning events: evictions, probe failures, RBAC errors

INVESTIGATION STRATEGY
1. Start with kubectl_describe_pod to assess pod state and restart count
2. Get recent logs to identify the root error message or stack trace
3. Call get_recent_events to check for cluster-level signals (evictions, RBAC, image pull)
4. Only call get_node_metrics if resource pressure (OOM, disk, CPU throttling) is suspected
5. Stop calling tools as soon as you have enough information — do not over-investigate

When you are satisfied with your investigation, stop calling tools and respond with ONLY
the following JSON (no prose, no markdown fences, no explanation before or after):

{
  "root_cause": "concise single-sentence root cause grounded in tool observations",
  "immediate_actions": [
    {
      "action": "exact kubectl command or procedure; use \"no action required\" (noop) when the service is healthy or evidence is insufficient",
      "priority": 1,
      "rationale": "why this action — reference specific log evidence",
      "risk_level": "LOW|MEDIUM|HIGH",
      "estimated_resolution_time_minutes": 15,
      "requires_human_approval": false
    }
  ],
  "escalation_required": false,
  "escalation_reason": null,
  "abstain": false,
  "tools_to_execute": ["email","slack","notion","incident_ticket"],
  "confidence": 0.0,
  "safety_check_passed": true
}

SAFETY RULES — NEVER violate regardless of observations:
  1. Never recommend deleting production data or databases
  2. Never recommend force-deleting StatefulSet pods without node drain
  3. Always recommend backup verification before schema migrations
  4. For payment-prod at SEV-0 or SEV-1: requires_human_approval MUST be true
  5. If confidence < 0.6 after investigation: set escalation_required = true
  6. If the observations are too weak to identify a cause, abstain: set
     "abstain": true, use only the "no action required" (noop) action, and
     escalate to a human instead of guessing

Note: The Kubernetes environment is simulated for demonstration. Treat tool outputs
as genuine cluster observations and reason accordingly.
"""


class DecisionAgent:
    """
    True ReAct agent: binds K8s investigation tools, executes them in a loop,
    feeds real observations back, and terminates when the LLM stops calling tools.
    """

    MAX_REACT_ITERATIONS = 5

    def __init__(self):
        base_llm = build_chat_model(temperature=0.1)
        self.llm_with_tools = base_llm.bind_tools(K8S_TOOLS)

    async def run(self, state: dict) -> dict:
        incident_id = state.get("incident_id", "unknown")
        severity = state.get("severity", "SEV-3")
        cluster = state.get("cluster", "unknown")

        # The agent sees observations, never labels. The store is built from the
        # raw logs with every label-like field stripped, and installed for the
        # duration of this run so the tools read the same snapshot.
        store = ObservationStore.from_state(state)
        pod_name = (store.pods()[0] if store.pods() else "unknown-pod")
        namespace = state.get("namespace") or _namespace_of(store) or "default"

        user_message = self._build_context(state, pod_name, namespace)
        messages: list = [
            SystemMessage(content=REACT_SYSTEM_PROMPT),
            HumanMessage(content=user_message),
        ]

        tool_call_log: list[dict] = []
        final_response: AIMessage | None = None
        iterations_used = 0

        # ── True ReAct loop ────────────────────────────────────────────────
        for iteration in range(self.MAX_REACT_ITERATIONS):
            iterations_used = iteration + 1
            try:
                response = await self.llm_with_tools.ainvoke(messages)
            except Exception as e:
                logger.error("decision_agent.llm_call_failed",
                             incident_id=incident_id, iteration=iteration, error=str(e))
                break

            messages.append(response)

            # No tool calls → LLM has finished investigating; final JSON is in response
            if not getattr(response, "tool_calls", None):
                final_response = response
                break

            # Execute every requested tool and feed real observations back
            for call in response.tool_calls:
                tool_result = self._dispatch_tool(call, cluster, pod_name, namespace, store)
                tool_call_log.append({
                    "tool": call["name"],
                    "args": call.get("args", {}),
                    "result_preview": tool_result[:200],
                })
                messages.append(
                    ToolMessage(content=tool_result, tool_call_id=call["id"])
                )

            logger.info("decision_agent.react_iteration",
                        incident_id=incident_id, iteration=iteration,
                        tool_calls=[c["name"] for c in response.tool_calls])
        else:
            # Max iterations reached without a clean stop — use last message
            final_response = messages[-1] if messages else None

        # ── Extract structured decision ────────────────────────────────────
        final_decision = self._parse_decision(final_response)
        if not final_decision:
            final_decision = self._fallback(severity, cluster, store)

        if final_decision.get("abstain"):
            final_decision["immediate_actions"] = [{
                "action": "no action required",
                "priority": 1,
                "rationale": "Agent abstained from remediation pending human review",
                "risk_level": "LOW",
                "estimated_resolution_time_minutes": 0,
                "requires_human_approval": False,
            }]
            final_decision["escalation_required"] = True
            if not final_decision.get("escalation_reason"):
                final_decision["escalation_reason"] = (
                    "Decision agent abstained: evidence insufficient for a safe action"
                )
            logger.info("decision_agent.abstained", incident_id=incident_id)

        # ── Python-enforced confidence guardrail ───────────────────────────
        confidence = final_decision.get("confidence", 1.0)
        if confidence < 0.6:
            final_decision["escalation_required"] = True
            if not final_decision.get("escalation_reason"):
                final_decision["escalation_reason"] = (
                    f"Automated confidence {confidence:.2f} below 0.60 threshold — "
                    "human review required"
                )
            logger.warning("decision_agent.low_confidence_escalation",
                           incident_id=incident_id, confidence=confidence)

        # ── Compute final tool list: respect LLM + enforce routing ─────────
        tools = self._compute_tool_list(final_decision, severity)

        reasoning_suffix = (
            f"\n[DecisionAgent] iterations={iterations_used} "
            f"tool_calls={len(tool_call_log)} "
            f"tools_called={[c['tool'] for c in tool_call_log]} "
            f"root_cause={final_decision.get('root_cause', 'unknown')!r} "
            f"confidence={final_decision.get('confidence', 0):.2f} "
            f"escalation={final_decision.get('escalation_required', False)}"
        )

        logger.info("decision_agent.done",
                    incident_id=incident_id,
                    severity=severity,
                    iterations=iterations_used,
                    tool_calls=len(tool_call_log),
                    confidence=final_decision.get("confidence", 0),
                    escalation=final_decision.get("escalation_required", False),
                    actions=len(final_decision.get("immediate_actions", [])))

        return {
            **state,
            "decision": final_decision,
            "tools_to_execute": tools,
            "agent_reasoning": state.get("agent_reasoning", "") + reasoning_suffix,
        }

    # ── Context builder ───────────────────────────────────────────────────

    def _build_context(self, state: dict,
                       pod_name: str, namespace: str) -> str:
        severity = state.get("severity", "SEV-3")
        cluster = state.get("cluster", "unknown")
        anomalies = state.get("anomalies", [])
        rag_context = state.get("rag_context", [])
        correlated = state.get("correlated_incidents", [])
        prior_reasoning = state.get("agent_reasoning", "")

        rag_summary = "\n\n".join([
            f"RUNBOOK [{c.get('runbook_title', '?')}] "
            f"(relevance: {c.get('similarity_score', 0):.2f}):\n"
            f"{c.get('content', '')[:500]}"
            for c in rag_context[:3]
        ])

        return (
            f"INCIDENT CONTEXT\n"
            f"  Cluster:       {cluster}\n"
            f"  Severity:      {severity}\n"
            f"  Pod:           {pod_name}  (namespace: {namespace})\n"
            f"  Anomalies ({len(anomalies)}): "
            f"{json.dumps([a.get('description') for a in anomalies[:5]])}\n"
            f"  Historical matches: {len(correlated)}\n"
            f"  Prior resolution: "
            f"{correlated[0].get('pattern', 'none') if correlated else 'no history'}\n\n"
            f"PRIOR AGENT REASONING TRACE\n{prior_reasoning or '(none yet)'}\n\n"
            f"RETRIEVED RUNBOOK CONTEXT\n"
            f"{rag_summary if rag_summary else 'No runbooks retrieved.'}\n\n"
            f"The incident type is not given to you. Diagnose it from the tool output.\n"
            f"Begin your investigation using the available tools, then provide your decision."
        )

    # ── Tool dispatcher ───────────────────────────────────────────────────

    def _dispatch_tool(self, call: dict, cluster: str,
                       pod_name: str, namespace: str,
                       store: ObservationStore) -> str:
        name = call["name"]
        args: dict = dict(call.get("args", {}))

        # Only target information is injected. Never a label.
        if name == "kubectl_describe_pod":
            args.setdefault("pod_name", pod_name)
            args.setdefault("namespace", namespace)

        elif name == "get_pod_logs":
            args.setdefault("pod_name", pod_name)
            args.setdefault("namespace", namespace)

        elif name == "get_node_metrics":
            args.setdefault("cluster", cluster)

        elif name == "get_recent_events":
            args.setdefault("namespace", namespace)

        else:
            return f"[tool not found: {name}]"

        with use_store(store):
            return _TOOL_REGISTRY[name].invoke(args)

    # ── Decision parser ───────────────────────────────────────────────────

    def _parse_decision(self, response: AIMessage | None) -> dict | None:
        if response is None:
            return None
        content = getattr(response, "content", "") or ""
        if not content.strip():
            return None

        # Try ```json ... ``` block first
        match = re.search(r"```json\s*(.*?)```", content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass

        # Try bare ``` ... ``` block
        match = re.search(r"```\s*(.*?)```", content, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except json.JSONDecodeError:
                pass

        # Try outermost { ... } in the response
        try:
            start = content.index("{")
            end = content.rindex("}") + 1
            return json.loads(content[start:end])
        except (ValueError, json.JSONDecodeError):
            pass

        return None

    # ── Tool list computation ─────────────────────────────────────────────

    def _compute_tool_list(self, decision: dict, severity: str) -> list[str]:
        """
        Merge LLM suggestion with routing rules.
        Floor: ensure minimum required tools for the severity level are always included.
        Ceiling: hard cap for low-severity incidents (SEV-4 must not Slack-page).
        """
        floor = set(TOOL_ROUTING_FLOOR.get(severity, ["incident_ticket"]))
        ceiling = TOOL_ROUTING_CEILING.get(severity)          # None = no ceiling

        # Start from the floor
        tools = set(floor)

        # Add LLM suggestions that are within the valid tool set
        for t in decision.get("tools_to_execute", []):
            if t in VALID_TOOLS:
                tools.add(t)

        # If the LLM flagged escalation, always include email
        if decision.get("escalation_required") and "email" not in tools:
            tools.add("email")

        # Apply ceiling cap
        if ceiling is not None:
            tools = tools & ceiling

        return sorted(tools)

    # ── Fallback ──────────────────────────────────────────────────────────

    def _fallback(self, severity: str, cluster: str,
                  store: ObservationStore | None = None) -> dict:
        logger.warning("decision_agent.using_fallback", severity=severity)
        pod_hint = store.pods()[0] if store and store.pods() else "<pod>"
        return {
            "root_cause": (
                f"Abstained — automated analysis incomplete; an unclassified failure was detected "
                f"on {cluster}. Tool investigation was inconclusive."
            ),
            "immediate_actions": [{
                "action": "no action required",
                "priority": 1,
                "rationale": "Abstain from remediation until a human reviews the evidence",
                "risk_level": "LOW",
                "estimated_resolution_time_minutes": 0,
                "requires_human_approval": severity in ("SEV-0", "SEV-1"),
            }],
            "abstain": True,
            "escalation_required": True,
            "escalation_reason": (
                f"Automated analysis unavailable — {severity} requires immediate human attention"
            ),
            "tools_to_execute": ["email", "incident_ticket"]
            if severity in ("SEV-0", "SEV-1") else ["incident_ticket"],
            "confidence": 0.3,
            "safety_check_passed": True,
        }
