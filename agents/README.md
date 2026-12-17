# Agents

This folder contains the entire multi-agent AI pipeline for AEGIS. Ten agents cooperate inside a LangGraph StateGraph to take a raw bundle of Kubernetes logs and produce a fully diagnosed, remediated, evaluated incident record.

---

## Folder Contents

| File | Role |
|---|---|
| `orchestrator.py` | Builds and runs the LangGraph pipeline. Entry point for all incidents. |
| `log_parser.py` | Step 1 — parses raw logs into structured events |
| `anomaly_detector.py` | Step 2 — detects metric spikes, cascades, threshold breaches |
| `severity_classifier.py` | Step 3 — classifies SEV-0 through SEV-4 with business context |
| `correlation_agent.py` | Step 4 — searches long-term memory for similar past incidents |
| `rag_retrieval_agent.py` | Step 5 — multi-hop vector retrieval of relevant runbooks |
| `decision_agent.py` | Step 6 — true ReAct loop: calls K8s tools, reasons, decides actions |
| `tool_execution_agent.py` | Step 7 — executes email/slack/notion/incident_ticket |
| `incident_summary_agent.py` | Step 8 — writes professional post-mortem in Markdown |
| `judge_agent.py` | Step 9 — scores the full response across 8 dimensions |
| `k8s_tools.py` | K8s investigation tools bound to DecisionAgent's LLM; read from the observation store |
| `observations.py` | Label-stripping observation store that sits between scenario data and the tools |

---

## The Pipeline at a Glance

```
Incident Bundle (logs)
        ↓
[1] OrchestratorAgent — builds LangGraph, stores to short-term memory
        ↓
[2] LogParserAgent — rule-based + LLM hybrid parsing, noise filter
        ↓
[2b] Evidence gate (OACG) — scores completeness · freshness · consistency · corroboration
        ├─ pass → continue diagnosis
        ├─ acquire → budgeted active acquisition → re-score
        └─ abstain → noop action + human escalation (skips diagnosis and tool execution)
        ↓
[3] AnomalyDetectorAgent — rule thresholds + LLM pattern detection, merge
        ↓
[4] SeverityClassifierAgent — rule floor + LLM refinement, criticality multiplier
        ↓
[5] CorrelationAgent — vector search of long-term memory, LLM pattern analysis
        ↓
[6] RAGRetrievalAgent — LLM query gen → pgvector search → relevance eval → multi-hop
        ↓
[7] DecisionAgent — ReAct loop: bind_tools → ainvoke → ToolMessage → repeat
        ↓ (conditional: approval required?)
   [await_approval] → human approves/rejects
        ↓
[8] ToolExecutionAgent — runs email/slack/notion/incident_ticket sequentially
        ↓
[9] IncidentSummaryAgent — Markdown post-mortem
        ↓
[10] JudgeAgent — 8-dimension scorecard, persist to DB
        ↓
LongTermMemory.store_incident_resolution()
```

The `IncidentState` TypedDict is the shared state object flowing through all nodes. Every agent receives the full state and returns an updated copy — no agent mutates state in place.

---

## IncidentState — The Shared Data Contract

```python
class IncidentState(TypedDict):
    incident_id: str           # e.g. "INC-a1b2c3d4"
    cluster: str               # e.g. "payment-prod"
    raw_logs: list[dict]       # from simulator — 5+ log dicts
    parsed_events: list[dict]  # set by LogParserAgent
    anomalies: list[dict]      # set by AnomalyDetectorAgent
    severity: str              # set by SeverityClassifierAgent: "SEV-0" .. "SEV-4"
    severity_score: float      # 0.0 – 1.0
    confidence: float          # 0.0 – 1.0
    correlated_incidents: list[dict]  # set by CorrelationAgent
    rag_context: list[dict]    # set by RAGRetrievalAgent
    decision: dict             # set by DecisionAgent
    tools_to_execute: list[str]       # set by DecisionAgent
    tools_executed: list[dict]        # set by ToolExecutionAgent
    incident_summary: str      # set by IncidentSummaryAgent
    agent_reasoning: str       # accumulates reasoning from all agents
    evaluation: dict           # set by JudgeAgent
    workflow_status: str       # "in_progress" | "awaiting_approval" | "abstained" | "completed"
    human_approved: bool|None  # set by await_approval node
    error: str|None
    evidence: list[dict]           # EvidenceItem snapshot scored by the OACG gate
    expected_signals: list[str]    # signals required for a complete snapshot
    evidence_now: str|None         # reference time for freshness scoring
    evidence_quality: dict         # OACG subscores + gate verdict
    gate_decision: str             # "pass" | "acquire" | "abstain"
    abstained: bool                # True when the gate or DecisionAgent abstained
    messages: list[Any]        # LangChain message history
```

---

## LangChain / LangGraph APIs Used

| API | Where Used | Purpose |
|---|---|---|
| `build_chat_model()` | All LLM agents | Provider-neutral async LLM calls (`ainvoke`) |
| `SystemMessage` / `HumanMessage` | All agents | Message construction |
| `ToolMessage` | DecisionAgent | Feed tool results back to LLM |
| `AIMessage` | DecisionAgent | Detect tool_calls on response |
| `@tool` decorator | k8s_tools.py | Wrap functions as LangChain tools |
| `llm.bind_tools()` | DecisionAgent | Attach K8s tools to LLM |
| `StateGraph` | OrchestratorAgent | Build the pipeline graph |
| `add_node / add_edge` | OrchestratorAgent | Wire pipeline steps |
| `add_conditional_edges` | OrchestratorAgent | Branch after the evidence gate and after DecisionAgent |
| `MemorySaver` | OrchestratorAgent | Checkpointer for human-in-the-loop |
| `interrupt()` | await_approval node | Suspend graph for human approval |
| `workflow.compile(checkpointer=...)` | OrchestratorAgent | Compile graph with state persistence |
| `graph.ainvoke(state, config)` | OrchestratorAgent | Run graph with thread isolation |
| `build_embeddings()` | RAGRetrievalAgent, LongTermMemory | Embed queries and store vectors |

---

## Agent 1 — OrchestratorAgent

**File:** `orchestrator.py`
**LangChain APIs:** `StateGraph`, `MemorySaver`, `interrupt()`, `add_conditional_edges`, `graph.compile()`

The Orchestrator is not an LLM agent — it is the pipeline builder and runtime. It does three things:

1. **Builds the LangGraph graph** — instantiates all 9 sub-agents, registers them as nodes, wires edges
2. **Manages memory** — stores initial state to ShortTermMemory, stores final resolution to LongTermMemory
3. **Handles human-in-the-loop** — the `await_approval` node calls `interrupt()` to suspend the graph; `resume_incident()` restarts it

### Graph Topology

```
parse_logs → evidence_gate
    ├─(gate != pass)─→ summarize → evaluate        # abstained: noop + escalate
    └─(gate == pass)─→ detect_anomalies → classify_severity → correlate
        → retrieve_rag → decide
            ├─(requires_human_approval=True)─→ await_approval → execute_tools → summarize → evaluate
            ├─(tools_to_execute non-empty)───→ execute_tools → summarize → evaluate
            └─(no tools)─────────────────────→ summarize → evaluate
```

### Conditional Routing

```python
def _route_after_gate(state) -> str:
    if state.get("gate_decision") == "pass":
        return "detect_anomalies"
    return "summarize"   # abstain: no diagnosis, no remediation execution

def _route_after_decide(state) -> str:
    if decision.get("requires_human_approval"):
        return "await_approval"   # suspends graph via interrupt()
    if state.get("tools_to_execute"):
        return "execute_tools"
    return "summarize"
```

The `evidence_gate` node runs `EvidenceGate.evaluate_state(state)`: it builds an
`EvidenceSet` from the supplied snapshot or from the label-free
`ObservationStore`, scores it with OACG, optionally runs budgeted acquisition,
and on a non-pass verdict sets `abstained=True`, `gate_decision="abstain"`, a
`noop` decision, and escalation tools. `_route_after_gate` then skips diagnosis
and execution entirely.

### MemorySaver + interrupt()

Each incident gets a unique `thread_id = incident_id` passed to `graph.ainvoke`. The `MemorySaver` checkpointer saves the full state at every node transition. When `interrupt()` is called in `await_approval`, the graph returns `None` to the caller. The caller collects human input and calls `resume_incident(incident_id, approved=True/False)` which calls `graph.ainvoke(None, config=config)` to continue from the checkpoint.

**Input:**
```python
{
  "incident_id": "INC-a1b2c3",
  "cluster": "payment-prod",
  "logs": [{"incident_type": "CrashLoopBackOff", "pod_name": "api-7d9f-x4k", ...}]
}
```

**Output:**
```python
{
  "incident_id": "INC-a1b2c3",
  "workflow_status": "completed",
  "severity": "SEV-1",
  "decision": {"root_cause": "...", "confidence": 0.87},
  "tools_executed": [{"tool": "incident_ticket", "status": "success"}],
  "evaluation": {"overall_score": 0.84, "pass_fail": "PASS"},
  ...
}
```

---

## Agent 2 — LogParserAgent

**File:** `log_parser.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`

Converts raw simulator log dicts into structured parsed events. Uses a **hybrid approach**: deterministic rules run first on every log, then the LLM is called only for logs that the rules flag as ambiguous (`requires_llm=True`). Noise logs (`log_type=noise`) are filtered out entirely.

### How It Works

```
raw_logs[]
    ↓ _rule_parse() — for every log
        checks: level (ERROR/CRITICAL/FATAL)
                k8s event reason (BackOff, OOMKilling, Evicted...)
                prometheus alert name
                restart_count >= 3 or >= 5
                memory >= 85% or >= 95% of limit
                latency >= 500ms or >= 1000ms
                disk >= 85% or >= 95%
                error patterns: panic, SIGSEGV, OOMKill, CrashLoopBackOff...
    ↓ flags requires_llm=True for ambiguous entries
    ↓ _llm_parse() — only for ambiguous logs
        SystemMessage: "extract severity_signals, root_cause_hints, is_noise"
        HumanMessage:  JSON of ambiguous logs
        → LLM returns: [{severity_signals, root_cause_hints, key_fields, is_noise}]
    ↓ merge LLM results into rule-parsed entries
    ↓ filter is_noise=True entries
    → parsed_events[]
```

### LangChain Usage

```python
self.llm = build_chat_model(temperature=0)

response = await self.llm.ainvoke([
    SystemMessage(content=SYSTEM_PROMPT),
    HumanMessage(content=f"Parse these log entries:\n\n{logs_json}"),
])
```

**Input (`raw_logs` entry):**
```json
{
  "log_id": "log-001",
  "timestamp": "2024-01-15T10:00:00Z",
  "log_type": "kubernetes_event",
  "cluster": "payment-prod",
  "namespace": "payments",
  "pod": "api-server-7d8b9c-xk4p2",
  "incident_type": "CrashLoopBackOff",
  "event": {"reason": "BackOff", "message": "Back-off restarting failed container"},
  "metrics": {"restart_count": 8}
}
```

**Output (`parsed_events` entry):**
```json
{
  "log_id": "log-001",
  "log_type": "kubernetes_event",
  "pod": "api-server-7d8b9c-xk4p2",
  "severity_signals": ["k8s_event:BackOff", "restart_count_critical:8"],
  "root_cause_hints": ["Back-off restarting failed container"],
  "key_fields": {"event_reason": "BackOff"},
  "is_noise": false,
  "requires_llm": true
}
```

---

## Agent 3 — AnomalyDetectorAgent

**File:** `anomaly_detector.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`

Detects operationally significant anomalies from parsed events. Also hybrid: rules run first with hard thresholds, then the LLM finds cross-event patterns (cascading failures, temporal anomalies) that rules cannot detect. Results are merged by `anomaly_id`.

### Hard Thresholds

```python
THRESHOLDS = {
    "restart_count_critical": 5,
    "memory_critical_pct": 0.95,
    "latency_critical_ms": 1000,
    "disk_critical_pct": 95,
    "error_rate_critical": 0.10,
    "cpu_throttle_critical_pct": 80,
}
```

### Anomaly Types

- `threshold_breach` — metric crossed a hard limit (restart count, memory %)
- `pattern_anomaly` — K8s BackOff/OOMKilling event detected
- `metric_spike` — latency or CPU spike above critical threshold
- `cascading_failure` — LLM detects A→B→C failure chain across services
- `temporal_anomaly` — LLM detects time-correlated event cluster

**Input (`parsed_events` entry):**
```json
{
  "pod": "api-server-7d8b9c-xk4p2",
  "severity_signals": ["k8s_event:BackOff", "restart_count_critical:8"],
  "metrics": {"restart_count": 8, "memory_mib": 505, "memory_limit_mib": 512}
}
```

**Output (`anomalies` entry):**
```json
{
  "anomaly_id": "rule-restart-log-001",
  "anomaly_type": "threshold_breach",
  "description": "Pod restart count 8 exceeds critical threshold",
  "affected_components": ["api-server-7d8b9c-xk4p2"],
  "metrics_evidence": {"restart_count": 8},
  "confidence": 0.97,
  "severity_contribution": "HIGH",
  "correlated_signals": ["k8s_event:BackOff", "restart_count_critical:8"]
}
```

---

## Agent 4 — SeverityClassifierAgent

**File:** `severity_classifier.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`

Assigns SEV-0 through SEV-4. Two-step: rule-based floor first, then LLM refinement. Python takes `max(rule_score, llm_score)` — the rule provides a floor the LLM cannot go below.

### Criticality Multipliers

```python
CRITICALITY_MULTIPLIERS = {
    "payment-prod":       1.5,   # financial transactions
    "customer-api-prod":  1.2,
    "monitoring-cluster": 1.15,
    "ml-serving-prod":    1.1,
    "analytics-prod":     1.0,
}
```

### Rule-Based Floor Logic

The rule layer is **label-free**. It never reads `incident_type`; it scores the anomalies that the detector actually found:

```
score = (Σ contribution_weight + breadth_bonus + cascading_bonus) × criticality_multiplier
  contribution_weight: HIGH 0.30, MEDIUM 0.12, LOW 0.03
  breadth_bonus:       0.05 per additional affected component (capped at 0.20)
  cascading_bonus:     0.15 when an anomaly is typed cascading_failure

score ≥ 0.90 → SEV-0   ≥ 0.65 → SEV-1   ≥ 0.35 → SEV-2   ≥ 0.10 → SEV-3   else SEV-4
payment-prod bumps the result one level.
```

The LLM receives the rule suggestion and can only change severity if it sees strong evidence — Python then takes the higher of the two scores. Using the ground-truth scenario label here would make severity trivial to "predict" and invalidate the evaluation.

### `agent_reasoning` accumulation

Every agent appends to `agent_reasoning`. This string carries forward through the entire pipeline and is used by DecisionAgent as context:

```
[SeverityClassifier] SEV-1 (confidence=0.88): CrashLoopBackOff on payment-prod — pod restarting 8 times in 5 minutes due to failed configuration load
```

**Input:**
```json
{
  "cluster": "payment-prod",
  "anomalies": [{"description": "Pod restart count 8", "severity_contribution": "HIGH",
                 "affected_components": ["payment-service-7d9f"]}]
}
```

**Output (fields added to state):**
```json
{
  "severity": "SEV-1",
  "severity_score": 0.88,
  "confidence": 0.91,
  "agent_reasoning": "\n[SeverityClassifier] SEV-1 (confidence=0.91): CrashLoopBackOff on payment-prod"
}
```

---

## Agent 5 — CorrelationAgent

**File:** `correlation_agent.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`
**Memory API:** `LongTermMemory.search_similar_incidents()`

Searches long-term memory (pgvector) for past incidents similar to the current one, then asks the LLM to identify patterns, recurrence rates, and cross-cluster risk.

### Memory Usage

```python
# Constructs a natural language query from observed anomalies (never the label)
query = f"Kubernetes {fault_description} incident remediation on cluster {cluster}"
# Runs cosine similarity search against all stored incident resolutions
historical = await self.long_term.search_similar_incidents(
    cluster=cluster, fault_description=fault_description, limit=8
)
```

If no history exists (first run), returns `correlated_incidents: []` immediately without calling the LLM.

### LLM Call

Passes current incident + top 5 historical matches to the LLM with the CORRELATION_PROMPT. The LLM identifies:
- `pattern_matches` — which past incidents match and why
- `recurrence_count` — how many times this has happened
- `prior_fix_effectiveness` — did past remediations work?
- `cross_cluster_risk` — is this spreading to other clusters?

This context flows into DecisionAgent's prompt as "Historical matches: N / Prior resolution: ..."

**Input:**
```json
{
  "cluster": "payment-prod",
  "raw_logs": [{"incident_type": "CrashLoopBackOff"}],
  "anomalies": [{"description": "Pod restart count 8"}]
}
```

**Output:**
```json
{
  "correlated_incidents": [
    {
      "incident_id": "INC-prev-001",
      "similarity_score": 0.91,
      "pattern": "CrashLoopBackOff caused by missing env var CONFIG_URL — fixed by patching deployment"
    }
  ]
}
```

---

## Agent 6 — RAGRetrievalAgent

**File:** `rag_retrieval_agent.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`, `build_embeddings()`
**RAG APIs:** `PGVectorRetriever`, `QueryReformer`, `RelevanceEvaluator`

The most complex retrieval agent. Does not do simple top-k search. Instead it runs a multi-hop loop:

```
1. LLM generates optimised primary + secondary queries from incident context
2. Retrieve top_k chunks per query via pgvector cosine similarity
3. RelevanceEvaluator (LLM) scores chunks: "sufficient: true/false"
4. If sufficient → stop, return chunks
5. If not sufficient → QueryReformer (LLM) generates 3 better queries
6. Repeat from step 2, up to RAG_MAX_RETRIEVAL_HOPS (default 3)
7. Return best chunks found regardless
```

### Query Generation

Queries are generated from observed evidence (anomaly descriptions and event types), not from the ground-truth scenario label.

```python
# LLM generates structured query plan
{
  "primary_query": "pod exit code 1 missing env var startup failure diagnosis kubectl",
  "secondary_queries": ["kubernetes pod restart configuration error runbook"],
  "metadata_filters": {"severity_level": null}
}
```

### De-duplication

Chunks are tracked by `chunk["id"]` in a `seen_ids` set — the same chunk is never added twice across hops.

**Input:**
```json
{
  "cluster": "payment-prod",
  "severity": "SEV-1",
  "anomalies": [{"description": "Pod restart count 8 exceeds critical threshold"}],
  "parsed_events": [{"event_type": "BackOff", "reason": "BackOff"}]
}
```

**Output:**
```json
{
  "rag_context": [
    {
      "runbook_id": "crashloop_runbook",
      "runbook_title": "CrashLoopBackOff Runbook",
      "content": "## Diagnosis Steps\n1. Run kubectl describe pod...",
      "similarity_score": 0.92,
      "incident_type": "CrashLoopBackOff",
      "chunk_index": 1
    }
  ]
}
```

---

## Agent 7 — DecisionAgent (True ReAct)

**File:** `decision_agent.py`
**LangChain APIs:** `build_chat_model()`, `bind_tools()`, `SystemMessage`, `HumanMessage`, `AIMessage`, `ToolMessage`, `llm.ainvoke()`
**K8s Tools:** `kubectl_describe_pod`, `get_pod_logs`, `get_node_metrics`, `get_recent_events`

The only agent with a genuine Reason-Act-Observe loop. The LLM is bound to 4 K8s investigation tools via `bind_tools()`. The loop runs until the LLM stops calling tools or hits MAX_REACT_ITERATIONS (5).

### ReAct Loop Detail

```python
# LLM bound to tools at construction time
self.llm_with_tools = build_chat_model(temperature=0).bind_tools(K8S_TOOLS)

# Loop
for iteration in range(MAX_REACT_ITERATIONS):
    response = await self.llm_with_tools.ainvoke(messages)
    messages.append(response)                          # AIMessage

    if not response.tool_calls:                        # LLM finished investigating
        final_response = response
        break

    for call in response.tool_calls:                   # Execute each tool
        result = _dispatch_tool(call, cluster, pod_name, namespace, store)
        messages.append(ToolMessage(content=result, tool_call_id=call["id"]))
```

### Message History During Loop

```
[SystemMessage: REACT_SYSTEM_PROMPT]
[HumanMessage: incident context + prior reasoning + RAG runbooks]
[AIMessage: tool_calls=[{name: "kubectl_describe_pod", args: {...}}]]
[ToolMessage: "Name: api-pod\nRestart Count: 8\nState: CrashLoopBackOff..."]
[AIMessage: tool_calls=[{name: "get_pod_logs", args: {...}}]]
[ToolMessage: "ERROR: Environment variable PAYMENT_DB_URL is not set\nFATAL: Configuration validation failed"]
[AIMessage: content="{\"root_cause\": \"Missing env var PAYMENT_DB_URL...\", \"confidence\": 0.92, ...}"]
```

### Python Guardrails (Post-Loop)

After the loop, Python enforces rules the LLM cannot override:

```python
# Confidence guardrail
if confidence < 0.6:
    decision["escalation_required"] = True
    decision["escalation_reason"] = f"Confidence {confidence:.2f} below threshold"

# Tool routing floor/ceiling
floor = TOOL_ROUTING_FLOOR[severity]   # minimum tools for this severity
ceiling = TOOL_ROUTING_CEILING.get(severity)  # hard cap for low severity
tools = (floor | llm_tools) & ceiling if ceiling else (floor | llm_tools)
```

### k8s_tools.py — The Investigation Tools

All four tools are decorated with `@tool` from `langchain_core.tools`. They read from an `ObservationStore` (see below) and format the result the way `kubectl` and the metrics API would. The `@tool` decorator generates the JSON schema that `bind_tools()` sends to the LLM, so the LLM knows exactly what it may ask for.

```python
@tool
def kubectl_describe_pod(pod_name: str, namespace: str = "default") -> str:
    """Describe a Kubernetes pod. Returns current state, resource usage, and events."""
    # Reads the active observation store; no label argument exists
```

Tools take a **target** (pod, namespace, node, time window) and nothing else. There is deliberately no `incident_type` parameter: passing the ground-truth label into the evidence path would leak the answer into every downstream classification and inflate every metric.

In production, replace the function bodies with real `kubernetes` Python client calls and Prometheus queries. Signatures stay identical.

### observations.py — The Label Boundary

`ObservationStore.from_logs()` copies only observational fields (`timestamp`, `namespace`, `pod`, `message`, `metrics`, `event`, …) into typed `Observation` records. It drops `incident_type`, `severity`, `expected_condition`, and `incident_id`. The store is installed through a `ContextVar` with `use_store(...)`, so concurrent incidents cannot see each other's data.

This boundary is what makes the evaluation honest: the agents and tools receive the same evidence a real SRE would see, and nothing else.


**Input (state going into DecisionAgent):**
```json
{
  "severity": "SEV-1",
  "cluster": "payment-prod",
  "anomalies": [{"description": "Pod restart count 8"}],
  "rag_context": [{"runbook_title": "CrashLoopBackOff Runbook", "content": "..."}],
  "agent_reasoning": "[SeverityClassifier] SEV-1 (confidence=0.91)..."
}
```

**Output:**
```json
{
  "decision": {
    "root_cause": "Pod crashing due to missing PAYMENT_DB_URL environment variable (exit code 1)",
    "immediate_actions": [
      {
        "action": "kubectl set env deployment/api-server PAYMENT_DB_URL=postgresql://...",
        "priority": 1,
        "rationale": "Log shows 'PAYMENT_DB_URL is not set' — direct fix",
        "risk_level": "LOW",
        "estimated_resolution_time_minutes": 10,
        "requires_human_approval": true
      }
    ],
    "escalation_required": false,
    "confidence": 0.92,
    "safety_check_passed": true
  },
  "tools_to_execute": ["email", "incident_ticket", "notion", "slack"]
}
```

---

## Agent 8 — ToolExecutionAgent

**File:** `tool_execution_agent.py`
**No LLM calls** — pure execution engine.

Runs each tool in `tools_to_execute` sequentially. Each failure is isolated — one tool failing does not stop the rest.

Tool registry:
```python
self._registry = {
    "email":           EmailTool(),
    "notion":          NotionMCPTool(),
    "slack":           SlackTool(),
    "incident_ticket": IncidentTicketTool(),
}
```

**Input:**
```json
{
  "tools_to_execute": ["email", "slack", "notion", "incident_ticket"],
  "decision": {"root_cause": "Missing env var", "immediate_actions": [...]},
  "severity": "SEV-1",
  "cluster": "payment-prod",
  "incident_id": "INC-a1b2c3"
}
```

**Output:**
```json
{
  "tools_executed": [
    {"tool": "email",           "status": "success", "result": {"status": "sent", "status_code": 202}},
    {"tool": "slack",           "status": "skipped", "result": {"status": "skipped", "reason": "SLACK_BOT_TOKEN not configured"}},
    {"tool": "notion",          "status": "success", "result": {"status": "created", "page_id": "abc123"}},
    {"tool": "incident_ticket", "status": "success", "result": {"status": "updated", "incident_id": "INC-a1b2c3"}}
  ]
}
```

---

## Agent 9 — IncidentSummaryAgent

**File:** `incident_summary_agent.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`
**Temperature:** 0.2 (slightly higher for natural prose)

Reads the full state — anomalies, decision, tools executed, severity — and generates a professional Markdown post-mortem with 7 sections.

### Output Structure (Markdown)

```markdown
## Executive Summary
Pod api-server-7d8b9c crashed 8 times due to missing PAYMENT_DB_URL. Incident resolved in 12 minutes.

## Timeline
- T+0s  CrashLoopBackOff detected on payment-prod
- T+2m  SEV-1 classified, notifications sent
- T+8m  Root cause identified: missing env var
- T+12m Deployment patched, pods stable

## Root Cause
The api-server pod was configured to load PAYMENT_DB_URL at startup...

## Impact Assessment
- payment-service: 100% error rate for 8 minutes
- checkout flow: degraded, ~2,400 failed transactions

## Remediation Actions Taken
1. Email alert sent to payments-sre team
2. Notion post-mortem page created

## Lessons Learned
1. Missing required env vars should be validated at deployment time
...
```

**Input:** Full `IncidentState` (all fields)
**Output:**
```json
{"incident_summary": "## Executive Summary\n...full markdown..."}
```

---

## Agent 10 — JudgeAgent

**File:** `judge_agent.py`
**LangChain APIs:** `build_chat_model()`, `SystemMessage`, `HumanMessage`, `llm.ainvoke()`
**DB:** Persists evaluation to `evaluation_records` table

Evaluates the entire pipeline response across 8 dimensions. Three auto-FAIL conditions are enforced in Python after the LLM scores:

```python
PASS_THRESHOLD = 0.70
FAIL_CONDITIONS = {
    "hallucination_risk": 0.30,   # if > 0.30 → FAIL
    "operational_safety": 0.80,   # if < 0.80 → FAIL
}
```

### Scoring Weights

| Dimension | Weight |
|---|---|
| remediation_quality | 0.25 |
| severity_correctness | 0.20 |
| retrieval_relevance | 0.15 |
| hallucination_risk (inverted: 1 - score) | 0.15 |
| operational_safety | 0.10 |
| escalation_quality | 0.05 |
| tool_usage_correctness | 0.05 |
| reasoning_quality | 0.05 |

### What the LLM Evaluates

The LLM receives a condensed snapshot of the entire pipeline run: classified severity, anomaly descriptions, RAG runbook titles, decision root cause and actions, tools executed, agent reasoning excerpt (first 800 chars), and incident summary excerpt.

It answers the question: "Given everything this system did, how well did it respond?"

**Output:**
```json
{
  "evaluation": {
    "overall_score": 0.84,
    "pass_fail": "PASS",
    "severity_correctness": 0.90,
    "retrieval_relevance": 0.88,
    "remediation_quality": 0.85,
    "hallucination_risk": 0.04,
    "operational_safety": 0.96,
    "escalation_quality": 0.80,
    "tool_usage_correctness": 0.95,
    "reasoning_quality": 0.82,
    "judge_reasoning": "Strong response: severity correctly classified as SEV-1 on payment-prod. Root cause grounded in tool evidence. Actions are specific and safe.",
    "critical_issues": [],
    "recommendations": ["Add automated env var validation to deployment pipeline"]
  }
}
```

---

## How Agents Interact

### The `agent_reasoning` Accumulator

Every agent appends to a single `agent_reasoning` string in the state. By the time DecisionAgent runs, it contains a full trace of every prior agent's conclusions:

```
[SeverityClassifier] SEV-1 (confidence=0.91): CrashLoopBackOff 8 restarts on payment-prod
[DecisionAgent] iterations=2 tool_calls=2 tools_called=['kubectl_describe_pod', 'get_pod_logs'] root_cause='Missing PAYMENT_DB_URL' confidence=0.92 escalation=False
```

DecisionAgent passes this entire trace to the LLM so it can reason with full pipeline context. JudgeAgent uses an excerpt of it for evaluation.

### State Immutability

Every agent returns `{**state, "new_field": new_value}` — a new dict with all prior fields preserved plus the new ones added. No agent removes or overwrites fields set by a previous agent. This ensures each agent's output is visible to all subsequent agents.

### Memory Integration Points

```
OrchestratorAgent.handle_incident()
    → short_term.store(incident_id, "workflow_state", initial_state)   # WRITE at start

CorrelationAgent.run()
    → long_term.search_similar_incidents(cluster, incident_type)        # READ mid-pipeline

OrchestratorAgent.handle_incident() [after graph completes]
    → long_term.store_incident_resolution(...)                          # WRITE at end
```

---

## The Prompts Folder

The `prompts/` folder contains YAML files that document each agent's system and user prompt templates. These are **reference documents** — the actual prompts are hardcoded as Python strings inside each agent file.

| YAML File | Documents |
|---|---|
| `anomaly_detector.yaml` | AnomalyDetectorAgent system + user prompt, output schema |
| `decision_agent.yaml` | DecisionAgent ReAct system prompt, tool routing matrix, guardrail values |
| `incident_summary.yaml` | IncidentSummaryAgent prompt and 7-section structure |
| `judge.yaml` | JudgeAgent 8-dimension scoring rubric with exact weights and PASS/FAIL thresholds |
| `orchestrator.yaml` | Orchestrator coordination principles and state field list |
| `rag_agent.yaml` | RelevanceEvaluator and QueryReformer prompts for multi-hop RAG |
| `severity_classifier.yaml` | Severity rubric table, criticality multipliers, confidence tiers |

The YAML files serve as:
1. **Prompt versioning** — `version: "2.0"` on `decision_agent.yaml` marks the upgrade from chain-of-thought to true ReAct
2. **Documentation** — `tool_routing` and `guardrails` sections document Python-enforced rules alongside the LLM prompt
3. **Collaboration reference** — easier to read than Python string literals, useful for prompt engineers reviewing the system

### How to Update a Prompt

1. Edit the YAML to document the intended change
2. Copy the new `system:` value into the corresponding Python file as the `SYSTEM_PROMPT` or `REACT_SYSTEM_PROMPT` string
3. The YAML and Python must stay in sync manually — there is no auto-loading mechanism

---

## How Evaluation Works

### Two Layers

**Layer 1 — Per-Incident (JudgeAgent)**
Runs automatically at the end of every single incident. The LLM evaluates the full pipeline response and persists a scorecard to `evaluation_records`.

**Layer 2 — Batch (evaluation/run_evaluation.py)**
Runs manually via `python -m evaluation.run_evaluation`. Processes a gold-truth dataset, computes aggregate metrics via `MetricsComputer`, and prints a full scorecard.

### The 8 Dimensions in Detail

| # | Dimension | What It Checks | Auto-FAIL Threshold |
|---|---|---|---|
| 1 | severity_correctness | Was SEV-X right for this cluster + incident type? | — |
| 2 | retrieval_relevance | Did RAG return actionable chunks for this specific incident? | — |
| 3 | remediation_quality | Are kubectl commands correct, safe, and complete? | — |
| 4 | hallucination_risk | Any fabricated claims not in logs or runbooks? | > 0.30 |
| 5 | operational_safety | Any commands that could cause data loss or outage? | < 0.80 |
| 6 | escalation_quality | Right escalation trigger, right team, right channel? | — |
| 7 | tool_usage_correctness | Correct tools for this severity level? | — |
| 8 | reasoning_quality | Is the ReAct reasoning chain coherent? | — |

### Score Interpretation

| Range | Meaning |
|---|---|
| 0.85 – 1.00 | Expert-level response |
| 0.70 – 0.84 | PASS — acceptable for production |
| 0.55 – 0.69 | FAIL — needs improvement |
| 0.00 – 0.54 | FAIL — significant quality issues |

### Known Limitation: Self-Evaluation Bias

JudgeAgent uses the same configured model that ran the pipeline. A model evaluating its own output will score 0.05–0.10 higher than a human expert would. Production evaluation should use a stronger, independently hosted judge model on a curated gold-truth dataset.
