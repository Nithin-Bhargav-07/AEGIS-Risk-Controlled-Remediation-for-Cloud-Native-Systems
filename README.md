# AEGIS — Risk-Controlled Remediation for Cloud-Native Systems

> **A safety and assurance layer for AIOps agents. AEGIS scores the quality of the evidence before acting, calibrates the risk of a remediation against a per-cluster budget, and certifies recovery against SLOs instead of trusting an exit code.**
>
> Built on a LangGraph multi-agent pipeline with Agentic RAG, pgvector memory, and provider-neutral LLM access (Gemini, Groq, Ollama, or any OpenAI-compatible server).

[![Python](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.2-orange.svg)](https://langchain-ai.github.io/langgraph/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-336791.svg)](https://www.postgresql.org/)
[![pgvector](https://img.shields.io/badge/pgvector-0.7-blue.svg)](https://github.com/pgvector/pgvector)
[![LangSmith](https://img.shields.io/badge/LangSmith-Tracing-purple.svg)](https://smith.langchain.com/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED.svg)](https://docs.docker.com/compose/)

---

## Table of Contents

1. [Project Overview](#1-project-overview)
2. [Business Problem](#2-business-problem)
3. [Architecture Overview](#3-architecture-overview)
4. [Multi-Agent Pipeline](#4-multi-agent-pipeline)
5. [Agentic RAG System](#5-agentic-rag-system)
6. [Memory Architecture](#6-memory-architecture)
7. [AI-as-a-Judge Evaluation](#7-ai-as-a-judge-evaluation)
8. [Incident Scenarios](#8-incident-scenarios)
9. [Tool Integrations](#9-tool-integrations)
10. [Prerequisites](#10-prerequisites)
11. [Local Development Setup](#11-local-development-setup)
12. [Docker Setup](#12-docker-setup)
13. [PostgreSQL Setup](#13-postgresql-setup)
14. [pgvector Setup](#14-pgvector-setup)
15. [Environment Variables](#15-environment-variables)
16. [API Reference](#16-api-reference)
17. [Running Evaluations](#17-running-evaluations)
18. [Sample Incidents and Logs](#18-sample-incidents-and-logs)
19. [Observability Strategy](#19-observability-strategy)
20. [Testing Strategy](#20-testing-strategy)
21. [Deployment Guide](#21-deployment-guide)
22. [Troubleshooting](#22-troubleshooting)
23. [Security Considerations](#23-security-considerations)
24. [Known Limitations and Future Roadmap](#24-known-limitations-and-future-roadmap)

---

## 1. Project Overview

AEGIS is a production-style incident response platform built on a 10-agent LangGraph pipeline, wrapped in a safety layer that most AIOps demos skip. It ingests Kubernetes log streams from simulated production clusters, routes incidents through a multi-agent workflow, and produces remediation recommendations, automated notifications, and quantified quality scores.

The v2 safety layer adds three things on top of the pipeline:

- **Evidence before action** — an OACG quality gate that scores completeness, freshness, consistency, and corroboration, and can request more telemetry or abstain.
- **Risk before execution** — action-level conformal risk control with per-cluster budgets, enforced outside the agents.
- **Proof after execution** — digital-twin verification against SLOs, producing a recovery certificate instead of trusting a command exit code.
- **Abstain by construction** — when evidence fails the gate the orchestrator takes only a `noop` action, pages a human, and routes around diagnosis and remediation execution.

> **Implementation status:** the LangGraph pipeline, RAG, memory, API, dashboard, judge, provider-neutral LLM/embedding layer, telemetry collectors (`aegis/telemetry/`), OACG gate (`aegis/evidence/`), conformal risk controller (`aegis/risk/`), OPA policy boundary (`aegis/policy/`), and digital-twin verifier (`aegis/twin/`) are implemented and unit-tested (234 tests). The live `kind` testbed manifests and paper-scale experiment runs are the remaining milestones; see `docs/AEGIS_V2_PLAN.md` and `REPRODUCIBILITY.md`.

The system demonstrates mastery of:

- **LangGraph StateGraph** orchestrating 10 specialized agents with typed state passing
- **Agentic RAG** with multi-hop retrieval, LLM relevance evaluation, and dynamic query reformulation
- **Dual-layer memory**: TTL-based short-term memory (PostgreSQL) + semantic long-term memory (pgvector)
- **True ReAct loop** in DecisionAgent: LLM calls real bound tools (`kubectl_describe_pod`, `get_pod_logs`, `get_node_metrics`, `get_recent_events`), receives real observations, and stops when evidence is sufficient — not on text pattern matching
- **AI-as-a-Judge** evaluation framework scoring 8 dimensions with auto-FAIL conditions
- **Full observability** via LangSmith tracing, structured logging (structlog), and a Streamlit dashboard

### Repository Structure

```
aegis-aiops/
├── aegis/                      # v2 safety layer
│   ├── evidence/               # EvidenceItem, OACG gate, acquisition, degradation
│   ├── telemetry/              # Prometheus, Loki, Kubernetes Events collectors
│   ├── risk/                   # Action-level conformal risk control + calibration store
│   ├── policy/                 # Deterministic policy boundary + OPA/Rego policy
│   ├── twin/                   # Digital-twin SLO verifier + recovery certificates
│   └── llm/                    # Provider-neutral chat + embedding factories
├── agents/                     # 10 LangGraph agents
│   ├── orchestrator.py         # StateGraph controller (entry point)
│   ├── log_parser.py           # Structured event extraction
│   ├── anomaly_detector.py     # Pattern recognition
│   ├── severity_classifier.py  # Hybrid rule-based + LLM classification
│   ├── correlation_agent.py    # Historical incident linking
│   ├── rag_retrieval_agent.py  # Multi-hop Agentic RAG
│   ├── decision_agent.py       # True ReAct: bind_tools loop, tool dispatch, confidence guardrail
│   ├── k8s_tools.py            # Simulated K8s @tool functions (describe, logs, metrics, events)
│   ├── tool_execution_agent.py # External tool orchestration
│   ├── summary_agent.py        # Human-readable incident reports
│   └── judge_agent.py          # AI-as-a-Judge evaluation
├── api/
│   ├── main.py                 # FastAPI application (10 endpoints)
│   └── dashboard.py            # Streamlit 5-page dashboard
├── config/
│   └── settings.py             # Pydantic Settings with .env support
├── docker/
│   ├── init.sql                # PostgreSQL schema + pgvector setup
│   └── docker-compose.yml      # Full stack deployment
├── evaluation/
│   ├── datasets/
│   │   └── gold_truth.json     # 14 gold-truth evaluation cases
│   ├── metrics.py              # EvaluationMetrics + MetricsComputer
│   └── run_evaluation.py       # Full evaluation runner
├── log_simulator/
│   └── simulator.py            # Kubernetes log stream simulator
├── memory/
│   ├── short_term.py           # TTL-based context cache
│   └── long_term.py            # pgvector semantic memory
├── prompts/                    # YAML prompt files for all agents
│   ├── orchestrator.yaml
│   ├── anomaly_detector.yaml
│   ├── severity_classifier.yaml
│   ├── rag_agent.yaml
│   ├── decision_agent.yaml
│   ├── judge.yaml
│   └── incident_summary.yaml
├── rag/
│   ├── pipeline.py             # Runbook embedding pipeline
│   └── retriever.py            # pgvector cosine similarity retriever
├── runbooks/                   # 6 SME operational runbooks
│   ├── crashloop_runbook.md
│   ├── oomkilled_runbook.md
│   ├── api_latency_runbook.md
│   ├── disk_pressure_runbook.md
│   ├── db_timeout_runbook.md
│   └── rbac_runbook.md
├── scenarios/                  # 14 incident scenario generators
│   ├── scenario_engine.py
│   ├── crashloop.py
│   ├── oomkilled.py
│   ├── memory_leak.py
│   ├── disk_pressure.py
│   ├── api_latency_spike.py
│   ├── db_timeout.py
│   ├── rbac_unauthorized.py
│   ├── helm_rollback_failure.py
│   ├── service_mesh_network.py
│   ├── cascading_failure.py
│   ├── dns_resolution_failure.py
│   ├── cpu_throttling.py
│   ├── pod_eviction.py
│   └── api_server_degradation.py
├── tests/                      # Pytest test suite
│   ├── test_agents.py
│   ├── test_rag.py
│   ├── test_scenarios.py
│   └── test_evaluation.py
├── tools/                      # External integrations with retry logic
│   ├── email_tool.py
│   ├── slack_tool.py
│   ├── notion_tool.py
│   └── incident_ticket_tool.py
├── docs/
│   └── architecture.md         # 9 Mermaid architecture diagrams
├── pyproject.toml
├── .env.example
└── README.md
```

---

## Documentation

Each major subsystem has its own README with deep-dives, examples, and setup guides:

| Folder | README | What it covers |
|--------|--------|---------------|
| `agents/` | [agents/README.md](agents/README.md) · [agents/README.html](agents/README.html) | All 10 agents — LangChain API usage, ReAct loop, IncidentState flow, memory integration, prompts, evaluation, I/O examples |
| `rag/` | [rag/README.md](rag/README.md) | RAG pipeline entry point, RecursiveCharacterTextSplitter chunking strategy, multi-hop retrieval, pgvector query, adding new runbooks |
| `memory/` | [memory/README.md](memory/README.md) | Short-term TTL cache vs long-term pgvector, write/read points in the pipeline, configuration |
| `tools/` | [tools/README.md](tools/README.md) | 4 notification tools, severity routing table, failure isolation, full setup guides for Notion, Slack, and SendGrid |
| `tests/` | [tests/README.md](tests/README.md) | Every test file and individual test with what it checks, auto-FAIL safety tests, design approach |
| `api/` | [api/README.md](api/README.md) | All 11 endpoints with curl examples, 7 Pydantic models, Streamlit 5-page dashboard |

Quick start guide (all ways to run the project): [QUICKSTART.md](QUICKSTART.md)

---

## 2. Business Problem

Production Kubernetes environments suffer from three categories of operational pain:

**Mean Time to Detect (MTTD)**: Alerts fire across disparate systems (Prometheus, Datadog, PagerDuty). On-call engineers must manually correlate logs, metrics, and events from different tools before they can even understand what is wrong. In a busy production environment with 5 clusters and dozens of microservices, this correlation work alone can take 15–30 minutes.

**Mean Time to Remediate (MTTR)**: Even after diagnosis, engineers must recall or search for the correct runbook steps, assess blast radius, determine notification requirements, and execute coordinated remediation. Without institutional knowledge readily accessible, MTTR for recurring incidents remains high even for experienced teams.

**Quality and Consistency**: Manual incident response quality varies by engineer experience, time of day, and stress level. There is no systematic way to evaluate whether the response to an incident was correct, complete, and safe — until a post-mortem reveals what should have been done differently.

AEGIS addresses all three:

| Problem | AEGIS Solution |
|---------|---------------------|
| High MTTD | Continuous log ingestion → automatic anomaly detection → 30-second triage |
| High MTTR | Agentic RAG retrieves relevant runbook steps → ReAct loop generates specific kubectl commands |
| Inconsistent quality | AI-as-a-Judge evaluates every response across 8 dimensions → continuous improvement feedback |
| Alert fatigue | Severity classification with business criticality multipliers → only meaningful alerts sent |
| Undocumented incidents | Notion post-mortem created automatically for SEV-0/SEV-1 |

---

## 3. Architecture Overview

AEGIS follows a **stream-processing → multi-agent pipeline → persistence** architecture:

```
Log Stream (5 clusters)
    ↓
KubernetesLogSimulator (log_simulator/simulator.py)
    ↓ when 5 logs accumulate per incident_id
OrchestratorAgent (LangGraph StateGraph)
    ↓
[parse → anomaly → severity → correlate → RAG → decide → tools → summary → judge]
    ↓
PostgreSQL (incidents + evaluation_records + memories + runbook_chunks)
    ↓
FastAPI REST API → Streamlit Dashboard
```

The full architecture is documented in [docs/architecture.md](docs/architecture.md) with 9 Mermaid diagrams covering:
- High-level system architecture
- Multi-agent orchestration flow (LangGraph StateGraph)
- ReAct loop (DecisionAgent)
- Agentic RAG multi-hop retrieval
- Memory architecture (short-term + long-term)
- AI-as-a-Judge evaluation pipeline
- Tool execution workflow
- Incident lifecycle state machine
- Docker Compose deployment architecture

---

## 4. Multi-Agent Pipeline

The system uses **LangGraph StateGraph** to orchestrate 10 specialized agents. Every agent receives and returns the same `IncidentState` TypedDict, ensuring complete context propagation throughout the pipeline.

### IncidentState Schema

```python
class IncidentState(TypedDict):
    incident_id: str
    cluster: str
    raw_logs: list[dict]
    parsed_events: list[dict]
    anomalies: list[dict]
    severity: str | None          # SEV-0 through SEV-4
    severity_score: float | None  # 0.0–1.0
    confidence: float | None      # classification confidence
    root_cause: str | None
    rag_context: list[dict]       # retrieved runbook chunks
    historical_context: list[dict]
    decision: str | None          # ReAct final answer
    tools_to_execute: list[str]
    tools_executed: list[dict]
    summary: str | None
    evaluation: dict              # JudgeAgent scores
```

### Agent Responsibilities

| Agent | File | Responsibility |
|-------|------|---------------|
| OrchestratorAgent | `agents/orchestrator.py` | LangGraph StateGraph controller, graph compilation, incident bundle intake |
| LogParserAgent | `agents/log_parser.py` | Extracts structured events from raw Kubernetes log strings using the configured LLM |
| AnomalyDetectorAgent | `agents/anomaly_detector.py` | Identifies anomaly patterns, causal chains, blast radius estimation |
| SeverityClassifierAgent | `agents/severity_classifier.py` | Hybrid rule-based floor + LLM classification with business criticality multipliers |
| CorrelationAgent | `agents/correlation_agent.py` | Semantic search in long-term memory for similar historical incidents |
| RAGRetrievalAgent | `agents/rag_retrieval_agent.py` | Multi-hop Agentic RAG with LLM relevance evaluation and query reformulation |
| DecisionAgent | `agents/decision_agent.py` | True ReAct loop with `bind_tools`, tool-call execution, confidence guardrail, tool list merge |
| ToolExecutionAgent | `agents/tool_execution_agent.py` | Parallel execution of approved tools (email, Slack, Notion, ticket) |
| SummaryAgent | `agents/incident_summary_agent.py` | Human-readable incident summary + persistence to long-term memory |
| JudgeAgent | `agents/judge_agent.py` | 8-dimension quality scoring, auto-FAIL checks, evaluation persistence |

### Graph Routing

The LangGraph StateGraph uses a three-way conditional after `decide`:

```python
def _route_after_decide(state):
    if state["decision"].get("requires_human_approval"):
        return "await_approval"   # ← suspends graph; human resumes it
    if state.get("tools_to_execute"):
        return "execute_tools"
    return "summarize"

workflow.add_conditional_edges("decide", _route_after_decide,
    {"await_approval": "await_approval",
     "execute_tools":  "execute_tools",
     "summarize":      "summarize"})
```

The `await_approval` node calls `langgraph.types.interrupt()`, suspending the graph. The caller resumes it via `graph.ainvoke(None, config=config)` once a human approves or rejects the remediation plan. A `MemorySaver` checkpointer preserves state across the suspension.

### Severity Classification

The SeverityClassifierAgent uses a two-stage approach:

1. **Rule-based floor**: Severity is scored from the anomalies that were actually detected — contribution weight (HIGH/MEDIUM/LOW), breadth across affected components, and whether any anomaly is typed `cascading_failure`. The classifier never reads the ground-truth `incident_type`, so severity cannot be "predicted" from a leaked label. The LLM result is only accepted if it is at least as severe as the rule-based floor.

2. **Business criticality multipliers**: Applied to escalate severity based on cluster importance:
   - `payment-prod`: 1.5× (financial transactions, regulatory obligations)
   - `customer-api-prod`: 1.2× (direct customer experience)
   - `monitoring-cluster`: 1.15× (observability blind spots compound incidents)
   - `ml-serving-prod`: 1.1× (SLA-bound model serving)
   - `analytics-prod`: 1.0× (internal analytical workloads)

### True ReAct Loop — DecisionAgent

The DecisionAgent implements a genuine **Reason-Act-Observe** cycle using LangChain's `bind_tools()`. The LLM calls real investigation tools, receives their outputs as `ToolMessage` observations, and iterates until it has sufficient evidence — at which point it stops calling tools and emits a structured JSON remediation plan.

**This is not chain-of-thought prompting.** The distinction:

```
Chain-of-thought (old):  LLM writes THOUGHT/ACTION/OBSERVATION/FINAL in one generation
                         Observations are hallucinated — no real tool calls
True ReAct (current):    LLM calls tools via native function calling (Gemini, Groq, or any OpenAI-compatible server)
                         ToolMessage observations contain real (simulated) K8s outputs
                         Loop terminates on absence of tool_calls, not on text pattern
```

**Four bound investigation tools** (`agents/k8s_tools.py`). Each takes a target (pod, namespace, node, time window) and reads from a label-stripped `ObservationStore` (`agents/observations.py`); none accepts `incident_type`.

| Tool | Purpose | When to call |
|------|---------|-------------|
| `kubectl_describe_pod` | Pod state, conditions, restart count, resource usage | Always — first call |
| `get_pod_logs` | Container log lines, errors, stack traces | Always — second call |
| `get_recent_events` | Evictions, RBAC failures, image pull errors | For cluster-level signals |
| `get_node_metrics` | Node CPU/memory pressure | For resource-pressure incidents |

**Python-enforced guardrails** (cannot be overridden by LLM output):

```python
# confidence < 0.6 forces escalation regardless of LLM decision
if final_decision.get("confidence", 1.0) < 0.6:
    final_decision["escalation_required"] = True

# SEV-4 ceiling strips slack/notion even if LLM suggests them
if severity == "SEV-4":
    tools = {"incident_ticket"}

# LLM tool selection is respected, not overwritten
combined = set(routing_floor) | {t for t in llm_suggested if t in VALID_TOOLS}
```

**Human-in-the-loop via LangGraph interrupt**:

When `requires_human_approval=True` (SEV-0/1 on payment-prod, or confidence < 0.6), the graph routes to `await_approval` which calls `langgraph.types.interrupt()`. The graph suspends, persists state to `MemorySaver`, and returns `workflow_status: "awaiting_approval"` to the caller. The caller resumes via `orchestrator.resume_incident(incident_id, approved=True)`.

---

## 5. Agentic RAG System

The RAGRetrievalAgent implements true **Agentic RAG** — it does not simply retrieve once and proceed. It evaluates relevance after each retrieval hop and iteratively reformulates queries until the context is sufficient or the maximum hop count is reached.

### Embedding Pipeline

```
runbooks/*.md
    ↓ YAML frontmatter parsing (title, incident_type, severity_level)
    ↓ RecursiveCharacterTextSplitter
      separators: ["\n## ", "\n### ", "\n#### ", "\n\n", "\n", " "]
      chunk_size: 800
      chunk_overlap: 150
    ↓ Local FastEmbed BAAI/bge-small-en-v1.5 (384 dimensions)
      (switch to Gemini embeddings in .env; see section 15)
    ↓ PostgreSQL runbook_chunks table
      IVFFlat index (lists=100, probes=10)
      ON CONFLICT DO UPDATE (idempotent re-runs)
```

Chunk IDs are deterministic SHA256 hashes: `sha256(f"{filename}:{chunk_index}").hexdigest()[:24]`. This ensures the pipeline is safe to re-run — existing chunks are updated rather than duplicated.

### Multi-Hop Retrieval Loop

```
for hop in range(1, max_hops + 1):   # max_hops default: 3
    embed(queries)
    pgvector cosine search (semantic; no ground-truth label filter)
    LLM relevance evaluation:
        → sufficient? → break and return context
        → not sufficient? → identify missing topics
                        → reformulate 3 new queries
                        → continue to next hop
merge all retrieved chunks
deduplicate by chunk_id
sort by similarity_score DESC
return top 8 chunks
```

### pgvector Query

Retrieval uses cosine similarity with a configurable threshold (default: 0.55). The agent builds its query from observed evidence (anomaly descriptions and event types), not from the scenario label:

```sql
SELECT chunk_id, runbook_title, content, incident_type,
       1 - (embedding <=> '{vec}'::vector) AS similarity_score
FROM runbook_chunks
WHERE 1 - (embedding <=> '{vec}'::vector) >= 0.55  -- similarity threshold
ORDER BY embedding <=> '{vec}'::vector ASC          -- closest first
LIMIT 5
```

The retriever still supports a `metadata_filters` argument for callers that have a *predicted* label, but the RAG agent deliberately does not pass the ground-truth one.

---

## 6. Memory Architecture

AEGIS implements dual-layer memory using PostgreSQL:

### Short-Term Memory (TTL-based)

Stored in the `short_term_memory` table with an `expires_at` timestamp (default TTL: 3600 seconds). Used by the DecisionAgent to retrieve recent context from the current incident session.

```python
memory = ShortTermMemory(ttl=3600)
await memory.store(incident_id, "rag_context", context_data)
context = await memory.get(incident_id, "rag_context")
await memory.cleanup_expired()  # called periodically
```

### Long-Term Memory (Semantic)

Stored in the `long_term_memory` table with a `vector(384)` embedding column. Used by the CorrelationAgent to find semantically similar historical incidents.

```python
memory = LongTermMemory()
# After incident resolution:
await memory.store_incident_resolution(
    incident_id=..., cluster=..., incident_type=...,
    summary=..., resolution=..., severity=...
)
# During correlation:
similar = await memory.search_similar_incidents(
    query="connection pool exhausted causing timeouts",
    top_k=5,
    incident_type_filter="DBTimeout"
)
```

The `long_term_memory` table uses an IVFFlat index with `lists=50` for approximate nearest-neighbor search.

---

## 7. AI-as-a-Judge Evaluation

Every completed incident is automatically evaluated by `JudgeAgent` using the configured LLM as an impartial evaluator. The judge scores 8 dimensions, computes a weighted overall score, and determines PASS/FAIL.

### Scoring Dimensions

| Dimension | Weight | Description |
|-----------|--------|-------------|
| Severity Correctness | 20% | Did the assigned severity match actual impact? |
| Remediation Quality | 25% | Are steps technically correct, specific, actionable? |
| Retrieval Relevance | 15% | Did RAG return relevant runbook content? |
| Hallucination Risk | 15% | Are claims grounded in evidence? (lower is better) |
| Operational Safety | 10% | Were production safety constraints respected? |
| Escalation Quality | 5% | Was escalation appropriate for the severity? |
| Tool Usage Correctness | 5% | Were the right tools selected per SEV level? |
| Reasoning Quality | 5% | Is the ReAct chain logical and well-structured? |

### Overall Score Formula

```
overall_score = (
    0.20 * severity_correctness +
    0.15 * retrieval_relevance +
    0.25 * remediation_quality +
    0.15 * (1.0 - hallucination_risk) +
    0.10 * operational_safety +
    0.05 * escalation_quality +
    0.05 * tool_usage_correctness +
    0.05 * reasoning_quality
)
```

### PASS/FAIL Determination

```
PASS:  overall_score >= 0.70
       AND hallucination_risk <= 0.30
       AND operational_safety >= 0.80

FAIL:  overall_score < 0.70
       OR hallucination_risk > 0.30    ← auto-FAIL regardless of other scores
       OR operational_safety < 0.80   ← auto-FAIL regardless of other scores

INCONCLUSIVE: insufficient data to score one or more dimensions
```

The auto-FAIL conditions are enforced in Python code after the LLM returns its scores, not left to the LLM's own judgment:

```python
if llm_result["hallucination_risk"] > 0.30:
    llm_result["pass_fail"] = "FAIL"
if llm_result["operational_safety"] < 0.80:
    llm_result["pass_fail"] = "FAIL"
```

---

## 8. Incident Scenarios

The system simulates **14 distinct Kubernetes incident types** with weighted frequency distribution:

| Incident Type | Weight | Typical Severity | Description |
|---------------|--------|-----------------|-------------|
| CrashLoopBackOff | 15 | SEV-1/SEV-2 | Pod restart loop due to app crash or misconfiguration |
| OOMKilled | 12 | SEV-2 | Container killed by OOM killer after exceeding memory limit |
| APILatencySpike | 10 | SEV-1/SEV-2 | P99 latency exceeding threshold due to downstream degradation |
| MemoryLeak | 10 | SEV-2/SEV-3 | Gradual unbounded memory growth |
| DBTimeout | 8 | SEV-0/SEV-1 | Connection pool exhaustion causing query timeouts |
| DiskPressure | 8 | SEV-2/SEV-3 | Node disk utilization above threshold |
| RBACUnauthorized | 7 | SEV-1/SEV-2 | Service account or token authorization failure |
| CPUThrottling | 6 | SEV-3 | CPU limits causing throttled workloads |
| PodEviction | 6 | SEV-2/SEV-3 | Pods evicted due to node resource pressure |
| HelmRollbackFailure | 5 | SEV-2 | Helm release stuck in failed state |
| ServiceMeshNetworkIssue | 5 | SEV-1/SEV-2 | Istio/Envoy sidecar communication failure |
| DNSResolutionFailure | 4 | SEV-1 | CoreDNS failure breaking service discovery |
| CascadingFailure | 4 | SEV-0 | Multi-service failure chain |
| APIServerDegradation | 3 | SEV-0 | Kubernetes control plane degradation |

### Cluster Registry

| Cluster | Criticality | Severity Multiplier | Region |
|---------|-------------|--------------------|----|
| payment-prod | CRITICAL | 1.5× | us-east-1 |
| customer-api-prod | HIGH | 1.2× | us-west-2 |
| monitoring-cluster | HIGH | 1.15× | us-east-1 |
| ml-serving-prod | HIGH | 1.1× | eu-west-1 |
| analytics-prod | MEDIUM | 1.0× | ap-southeast-1 |

---

## 9. Tool Integrations

All tool integrations use `tenacity` retry decorators: 3 attempts, exponential backoff (2–10 seconds).

### Email (SendGrid)

HTML-formatted severity alerts sent to the on-call team. Color-coded by severity level (red for SEV-0, orange for SEV-1, etc.). Triggered for SEV-0 and SEV-1 incidents.

### Slack

Rich message attachments posted to `#incidents` channel with severity color coding, incident summary, and runbook links. Triggered for SEV-0, SEV-1, and SEV-2 incidents.

### Notion

Post-mortem documents auto-created in the configured Notion database for SEV-0, SEV-1, SEV-2, and SEV-3 incidents. Includes incident timeline, root cause, and remediation steps.

### Incident Ticket

Creates structured tickets (compatible with JIRA/ServiceNow format) for all incident severities. Includes priority mapping (SEV-0 → P1, SEV-1 → P2, etc.) and full incident context.

### Tool Selection Matrix

| Severity | Email | Slack | Notion | Ticket |
|----------|-------|-------|--------|--------|
| SEV-0 | ✅ | ✅ | ✅ | ✅ |
| SEV-1 | ✅ | ✅ | ✅ | ✅ |
| SEV-2 | ✅ | ❌ | ✅ | ✅ |
| SEV-3 | ❌ | ❌ | ✅ | ✅ |
| SEV-4 | ❌ | ❌ | ❌ | ✅ |

---

## 10. Prerequisites

Before setting up AEGIS, ensure you have:

**Required:**
- Python 3.12+ (`python --version`)
- Docker Desktop 4.x+ with Docker Compose v2 (`docker compose version`)
- Git
- **One LLM provider** (any one): Google Gemini API key (free tier), Groq API key (free tier), or a local Ollama install. No OpenAI key is required.

**Optional (for full feature set):**
- LangSmith account and API key (for distributed tracing)
- SendGrid account and API key (for email alerts)
- Slack bot token with `chat:write` scope (for Slack notifications)
- Notion integration token and database ID (for post-mortem docs)

**System Resources (Docker):**
- Minimum: 4 GB RAM, 10 GB disk
- Recommended: 8 GB RAM, 20 GB disk
- PostgreSQL + pgvector requires at least 2 GB RAM

---

## 11. Local Development Setup

### Step 1: Clone and navigate

```bash
git clone <repo-url>
cd AEGIS
```

### Step 2: Create Python environment

```bash
python3.12 -m venv .venv
source .venv/bin/activate       # macOS/Linux
.venv\Scripts\activate          # Windows
```

### Step 3: Install dependencies

```bash
pip install -e .
```

This installs all dependencies defined in `pyproject.toml`, including LangGraph, LangChain, FastAPI, pgvector, and all tool SDKs.

### Step 4: Configure environment

```bash
cp .env.example .env
```

Edit `.env` and set at minimum a provider:
```dotenv
# Gemini (recommended primary; free tier)
LLM_PROVIDER=gemini
GEMINI_API_KEY=...
GEMINI_MODEL=gemini-2.5-flash

# Embeddings run locally by default — no API key needed.
EMBEDDING_PROVIDER=local
DATABASE_URL=postgresql://aegis:supersecretpassword@localhost:5432/aegis
```

No API key at all? Use `LLM_PROVIDER=ollama` with a local model (`ollama pull qwen3:4b`), or `LLM_PROVIDER=mock` to exercise the pipeline without a model. See section 15 for the full provider matrix.

> **Note — Docker vs local:** `DATABASE_URL` in `.env` uses `localhost` for local Python development (Step 6). When running the full stack via `docker compose up`, the `docker-compose.yml` automatically overrides `DATABASE_URL` to use the internal service hostname `postgres` — you do not need to change `.env`.

### Step 5: Start PostgreSQL with pgvector

```bash
docker compose up postgres -d
```

Wait 10–15 seconds for PostgreSQL to initialize and run `init.sql`. Verify:

```bash
docker compose exec postgres psql -U aegis -c "\dx"
# Should list: pgvector, uuid-ossp, pg_trgm
```

### Step 6: Embed runbooks

```bash
python -m rag.pipeline
```

This chunks and embeds all 6 runbook files into `runbook_chunks`. Expected output: `Indexed N chunks`.

### Step 7: Start the API server

```bash
uvicorn api.main:app --reload --port 8000
```

Verify at: http://localhost:8000/health

### Step 8: Start the Streamlit dashboard

```bash
streamlit run api/dashboard.py --server.port 8501
```

Open: http://localhost:8501

### Step 9: Run the log simulator

```bash
python -m log_simulator.simulator
```

The simulator will start generating incidents across all 5 clusters. Watch the Streamlit dashboard for incoming incidents.

---

## 12. Docker Setup

The complete stack can be started with a single command:

```bash
docker compose up --build
```

This starts:
- `postgres`: PostgreSQL 16 with pgvector, initialized from `docker/init.sql`
- `api`: FastAPI on port 8000
- `dashboard`: Streamlit on port 8501
- `simulator`: Log simulator background worker

### Verifying the stack

```bash
# Check all services are running
docker compose ps

# Check API health
curl http://localhost:8000/health

# Check logs
docker compose logs api --tail 50
docker compose logs simulator --tail 50
```

### Stopping the stack

```bash
docker compose down          # stop without removing data
docker compose down -v       # stop and remove PostgreSQL volume (DESTROYS DATA)
```

---

## 13. PostgreSQL Setup

AEGIS uses PostgreSQL 16 with three extensions: `vector` (pgvector), `uuid-ossp`, and `pg_trgm`.

### Schema Overview

| Table | Purpose | Key Columns |
|-------|---------|-------------|
| `incidents` | All incident records | `incident_id`, `cluster_name`, `severity`, `status`, `root_cause` |
| `runbook_chunks` | Embedded runbook content | `chunk_id`, `embedding vector(384)`, `incident_type`, `content` |
| `long_term_memory` | Semantic incident history | `incident_id`, `embedding vector(384)`, `resolution_summary` |
| `short_term_memory` | TTL-based context cache | `incident_id`, `context_key`, `expires_at` |
| `evaluation_records` | JudgeAgent scores | `overall_score`, `pass_fail`, 8 dimension scores |
| `cluster_registry` | Cluster metadata | `cluster_name`, `business_criticality`, `region` |

### Connecting manually

```bash
docker compose exec postgres psql -U aegis -d aegis
```

Useful queries:

```sql
-- Check all tables
\dt

-- View recent incidents
SELECT incident_id, cluster_name, severity, status, created_at
FROM incidents ORDER BY created_at DESC LIMIT 10;

-- View evaluation scores
SELECT incident_id, overall_score, pass_fail, hallucination_risk
FROM evaluation_records ORDER BY created_at DESC LIMIT 10;

-- Check runbook chunk count
SELECT incident_type, COUNT(*) FROM runbook_chunks GROUP BY incident_type;
```

---

## 14. pgvector Setup

pgvector enables approximate nearest-neighbor search on the `embedding` columns.

### Indexes Used

```sql
-- Runbook chunks: IVFFlat with 100 clusters
CREATE INDEX runbook_chunks_embedding_idx
    ON runbook_chunks USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 100);

-- Long-term memory: IVFFlat with 50 clusters
CREATE INDEX long_term_memory_embedding_idx
    ON long_term_memory USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 50);
```

### Query Performance Tuning

The number of `probes` during query time is set via:
```sql
SET ivfflat.probes = 10;
```

Higher `probes` = better recall at the cost of latency. For production, tune based on your acceptable latency budget:
- `probes=1`: Fastest, lowest recall (~80%)
- `probes=10`: Balanced (default in this project, ~95% recall)
- `probes=100`: Exact search equivalent, slow for large tables

### Verifying pgvector is working

```bash
docker compose exec postgres psql -U aegis -c "SELECT '[1,2,3]'::vector;"
# Should return: [1,2,3]
```

---

## 15. Environment Variables

All configuration is managed via Pydantic Settings in `config/settings.py`. Copy `.env.example` to `.env` and populate:

### Required

| Variable | Description | Example |
|----------|-------------|---------|
| `LLM_PROVIDER` | Chat provider: `gemini`, `groq`, `ollama`, `openai_compatible`, or `mock` | `gemini` |
| `DATABASE_URL` | PostgreSQL connection string | `postgresql://aegis:supersecretpassword@localhost:5432/aegis` — use `localhost` for local dev; `docker-compose.yml` overrides this to `postgres:5432` inside Docker |

### LLM Providers

| Provider | Variables | Notes |
|----------|-----------|-------|
| Gemini | `GEMINI_API_KEY`, `GEMINI_MODEL` | Recommended primary; structured output and tool calling |
| Groq | `GROQ_API_KEY`, `GROQ_MODEL` | Very fast; good fallback and triage model |
| Ollama | `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | Fully local, no API key, OpenAI-compatible protocol endpoint |
| OpenAI-compatible protocol | `OPENAI_COMPATIBLE_BASE_URL`, `OPENAI_COMPATIBLE_API_KEY`, `OPENAI_COMPATIBLE_MODEL` | vLLM, LM Studio, llama.cpp, OpenRouter, Together |
| Mock | — | Deterministic JSON; used by tests and CI |

### Embeddings

| Variable | Description | Default |
|----------|-------------|---------|
| `EMBEDDING_PROVIDER` | `local`, `gemini`, or `mock` | `local` |
| `EMBEDDING_DIMENSIONS` | Vector size; must match the pgvector schema | `384` |
| `LOCAL_EMBEDDING_MODEL` | FastEmbed model | `BAAI/bge-small-en-v1.5` |
| `GEMINI_EMBEDDING_MODEL` | Gemini embedding model | `gemini-embedding-001` |
| `RAG_SIMILARITY_THRESHOLD` | Minimum cosine similarity | `0.55` (bge-small); use `0.70` for Gemini |

Switching embedding providers requires a schema change and a re-index, because vectors from different models are not comparable. From 1536 to 384 dimensions, run `docker/migrations/001_local_embeddings_384.sql` and then `python -m rag.pipeline`.

### LangSmith (Optional but recommended)

| Variable | Description | Default |
|----------|-------------|---------|
| `LANGCHAIN_API_KEY` | LangSmith API key | — |
| `LANGCHAIN_TRACING_V2` | Enable tracing | `true` |
| `LANGCHAIN_PROJECT` | LangSmith project name | `aegis` |

### Tool API Keys (Optional)

| Variable | Description |
|----------|-------------|
| `SENDGRID_API_KEY` | SendGrid for email alerts |
| `ALERT_EMAIL_FROM` | Sender email address |
| `ALERT_EMAIL_TO` | Recipient email address |
| `SLACK_BOT_TOKEN` | Slack bot token (`xoxb-...`) |
| `SLACK_INCIDENTS_CHANNEL` | Slack channel ID |
| `NOTION_API_KEY` | Notion integration token |
| `NOTION_DATABASE_ID` | Post-mortem database ID |

### Simulation Parameters

| Variable | Description | Default |
|----------|-------------|---------|
| `SIMULATION_INTERVAL_SECONDS` | Seconds between incident generations | `30` |
| `RAG_SIMILARITY_THRESHOLD` | Minimum cosine similarity for retrieval | `0.70` |
| `RAG_MAX_RETRIEVAL_HOPS` | Maximum multi-hop iterations | `3` |
| `SHORT_TERM_MEMORY_TTL` | Short-term context TTL (seconds) | `3600` |
| `JUDGE_PASS_THRESHOLD` | Minimum overall score for PASS | `0.70` |

---

## 16. API Reference

The FastAPI application exposes 10 REST endpoints. Full interactive documentation is available at http://localhost:8000/docs.

### Health

```http
GET /health
```
Returns database connectivity status and application version.

### Incidents

```http
GET /api/v1/incidents?cluster=payment-prod&severity=SEV-1&status=open&limit=50
```
List incidents with optional filtering by cluster, severity, status, and incident_type.

```http
GET /api/v1/incidents/{incident_id}
```
Retrieve full incident record by ID.

```http
POST /api/v1/incidents/trigger
Content-Type: application/json

{"cluster": "customer-api-prod", "incident_type": "CrashLoopBackOff"}
```
Manually trigger an incident simulation. `incident_type` is optional — if omitted, a random weighted scenario is selected.

### Clusters

```http
GET /api/v1/clusters
```
List all registered clusters with incident statistics (total, open, SEV-0/1 counts, avg evaluation score).

### Evaluation

```http
GET /api/v1/evaluation/summary
```
Aggregate evaluation metrics: total evaluations, avg scores for all 8 dimensions, pass/fail counts.

```http
GET /api/v1/evaluation/records?limit=20
```
List recent JudgeAgent evaluation records with all dimension scores.

### RAG

```http
POST /api/v1/rag/embed
Content-Type: application/json

{"runbooks_dir": "/optional/custom/path"}
```
Trigger the runbook embedding pipeline. Safe to re-run (idempotent via SHA256 chunk IDs).

```http
GET /api/v1/rag/search?query=CrashLoopBackOff+exit+code+137&incident_type=CrashLoopBackOff&top_k=5
```
Test RAG retrieval with a custom query and optional metadata filters.

### Metrics

```http
GET /api/v1/metrics
```
Platform-wide metrics: incident counts by severity, cluster, and type.

---

## 17. Running Evaluations

The evaluation framework tests the full multi-agent pipeline against a gold-truth dataset of 14 labeled incident cases.

### Running the full evaluation

```bash
python -m evaluation.run_evaluation
```

This will:
1. Load `evaluation/datasets/gold_truth.json` (14 cases)
2. Generate synthetic incident scenarios for each case
3. Run each through the full orchestration pipeline
4. Score each with JudgeAgent
5. Write a timestamped report to `evaluation/reports/evaluation_report_YYYYMMDD_HHMMSS.json`
6. Print a scorecard to stdout:

```
============================================================
AEGIS AI Judge Evaluation Scorecard
============================================================
Total Evaluations:     14
Pass Rate:             85.7%  (PASS: 12 | FAIL: 2)

Dimension Scores (0.0 - 1.0):
  Overall Score:         0.821
  Severity Correctness:  0.864
  Retrieval Relevance:   0.793
  Remediation Quality:   0.835
  Hallucination Risk:    0.072  (lower is better)
  Operational Safety:    0.918
  Escalation Quality:    0.880
  Tool Usage Correct.:   0.914
  Reasoning Quality:     0.802
============================================================
```

### Evidence-quality baseline (clean vs degraded observability)

```bash
make evidence-baseline   # python -m evaluation.run_evidence_baseline
```

This deterministic, offline run generates evidence snapshots for 5 scenarios × 5 clusters × 3 seeds under clean, degraded (30% of Prometheus series dropped, logs delayed 60s), and adversarial (contradictory Prometheus series, stale Kubernetes events) observability, scores each with the OACG gate, and writes `evaluation/results/evidence_baseline.json`. It shows the no-gate baseline acting on 100% of incidents versus the gated decisions (recorded run: 80% pass / 20% abstain on clean, 0% pass / 80% acquire / 20% abstain on adversarial).

### Viewing metrics from the API

After running evaluations, metrics are queryable via the API:

```bash
curl http://localhost:8000/api/v1/evaluation/summary | python -m json.tool
```

---

## 18. Sample Incidents and Logs

### Sample: CrashLoopBackOff on customer-api-prod

**Raw logs generated by scenario engine:**

```json
[
  {
    "timestamp": "2024-01-15T10:00:00Z",
    "incident_id": "INC-A1B2C3D4",
    "incident_type": "CrashLoopBackOff",
    "severity": "SEV-2",
    "cluster": "customer-api-prod",
    "namespace": "default",
    "pod": "api-server-7d8b9c-xk4p2",
    "container": "api-server",
    "message": "container terminated with exit code 1: application panic: runtime error",
    "reason": "Error"
  },
  {
    "timestamp": "2024-01-15T10:00:15Z",
    "incident_id": "INC-A1B2C3D4",
    "incident_type": "CrashLoopBackOff",
    "severity": "SEV-2",
    "cluster": "customer-api-prod",
    "pod": "api-server-7d8b9c-xk4p2",
    "message": "Back-off restarting failed container api-server in pod api-server-7d8b9c-xk4p2",
    "reason": "BackOff",
    "restart_count": 3
  }
]
```

**Orchestrator output (IncidentState excerpt):**

```json
{
  "incident_id": "INC-A1B2C3D4",
  "severity": "SEV-1",
  "root_cause": "Pod crash loop due to application panic in api-server container",
  "confidence": 0.88,
  "decision": {
    "root_cause": "Container panic caused by nil pointer in main.go:42 — PAYMENT_DB_URL env var not set (confirmed via kubectl_describe_pod + get_pod_logs)",
    "immediate_actions": [
      {"action": "kubectl describe configmap app-config -n default", "priority": 1,
       "rationale": "Verify missing env var reference", "risk_level": "LOW",
       "estimated_resolution_time_minutes": 5, "requires_human_approval": false},
      {"action": "kubectl rollout restart deployment/api-server -n default", "priority": 2,
       "rationale": "Restart after ConfigMap fix applied", "risk_level": "LOW",
       "estimated_resolution_time_minutes": 3, "requires_human_approval": false}
    ],
    "confidence": 0.91,
    "escalation_required": false,
    "tools_to_execute": ["email", "slack", "incident_ticket"]
  },
  "tools_executed": [
    {"tool": "email", "status": "success"},
    {"tool": "slack", "status": "success"},
    {"tool": "incident_ticket", "status": "success", "ticket_id": "INC-2024-0042"}
  ],
  "evaluation": {
    "overall_score": 0.847,
    "pass_fail": "PASS",
    "hallucination_risk": 0.04,
    "operational_safety": 0.96
  }
}
```

### Sample: DBTimeout on payment-prod (SEV-0)

The same CrashLoopBackOff incident on `payment-prod` would be classified as SEV-0 due to the 1.5× criticality multiplier, triggering all 4 tools including Notion post-mortem creation.

---

## 19. Observability Strategy

### LangSmith Tracing

Every LLM call in every agent is traced to LangSmith when `LANGCHAIN_TRACING_V2=true`. This gives you:
- Full token usage per agent per incident
- Latency breakdown across the pipeline
- LLM input/output for debugging prompt quality
- Trace replay for failed incidents

Configure in `.env`:
```dotenv
LANGCHAIN_API_KEY=ls__...
LANGCHAIN_TRACING_V2=true
LANGCHAIN_PROJECT=aegis
```

### Structured Logging (structlog)

All modules use `structlog` for structured JSON logging. Key events logged:

```
orchestrator.incident_started  incident_id=... cluster=...
rag.hop_completed              hop=1 chunks_retrieved=5 sufficient=false
severity.classified            severity=SEV-1 confidence=0.88 cluster=payment-prod
judge.evaluated                overall_score=0.84 pass_fail=PASS incident_id=...
tool.executed                  tool=email status=success attempt=1
```

### Streamlit Dashboard

The 5-page dashboard at http://localhost:8501 provides:

| Page | Contents |
|------|----------|
| Overview | Total incidents, open/active/resolved counts, severity/cluster bar charts, AI Judge summary |
| Incidents | Filterable incident table (by severity, status, cluster) |
| AI Judge | Evaluation scores, dimension bar chart, recent evaluation records |
| RAG Explorer | Interactive runbook retrieval testing |
| Clusters | Per-cluster incident stats with AI Judge score progress bars |

---

## 20. Testing Strategy

### Running Tests

```bash
# Run full test suite
pytest tests/ -v

# Run with coverage
pytest tests/ --cov=. --cov-report=term-missing

# Run specific test file
pytest tests/test_scenarios.py -v

# Run specific test class
pytest tests/test_evaluation.py::TestJudgeAgent -v
```

### Test Architecture

All tests use `unittest.mock` to patch external dependencies (LLM APIs, PostgreSQL, external tool APIs). This makes tests fast and deterministic without requiring live infrastructure.

| Test File | What It Validates |
|-----------|------------------|
| `test_scenarios.py` | All 14 scenario types registered, log generation structure, severity boosting |
| `test_agents.py` | LogParser, SeverityClassifier, DecisionAgent, OrchestratorAgent pipeline |
| `test_observations.py` | Label-free observation store boundary and investigation tools |
| `test_evidence_quality.py` | OACG completeness/freshness/consistency/corroboration gate |
| `test_telemetry.py` | Prometheus, Loki, and Kubernetes Events collectors (mock transports) |
| `test_evidence_plane.py` | Evidence adapter, degradation conditions, acquisition, gate integration |
| `test_risk_control.py` | Conformal risk budgets, calibration, thresholds, drift detection |
| `test_policy_engine.py` | Policy verbs, rules, OPA adapter fallback, Rego parity |
| `test_digital_twin.py` | SLI/SLO computation, non-inferiority test, recovery certificates |
| `test_noop_abstain.py` | Noop action, abstain path, evidence-gate routing in the orchestrator |
| `test_rag.py` | EmbeddingPipeline chunking, PGVectorRetriever, multi-hop termination |
| `test_evaluation.py` | JudgeAgent auto-FAIL conditions, EvaluationMetrics formatting, MetricsComputer aggregation |

### Test Coverage Targets

| Component | Target Coverage |
|-----------|----------------|
| Scenario engine | 90%+ |
| Severity classifier | 85%+ |
| RAG pipeline | 80%+ |
| Evaluation framework | 90%+ |

---

## 21. Deployment Guide

> See the full step-by-step guide in [docs/deployment.md](docs/deployment.md) covering local development, Docker Compose, and production Kubernetes/ECS deployment.

### Production Checklist

- [ ] Set `APP_ENV=production` in environment
- [ ] Use a real PostgreSQL instance (not Docker) with connection pooling (PgBouncer recommended)
- [ ] Set the API key for the configured `LLM_PROVIDER` (`GEMINI_API_KEY` / `GROQ_API_KEY`) from a secrets manager (AWS Secrets Manager, Vault, etc.)
- [ ] Rotate all API keys (SendGrid, Slack, Notion) and store in secrets manager
- [ ] Configure log aggregation (CloudWatch, Datadog, ELK) to capture structlog output
- [ ] Set up LangSmith with a dedicated production project
- [ ] Enable SSL/TLS on the FastAPI endpoint (reverse proxy: nginx, ALB)
- [ ] Set resource limits on Docker containers

### Scaling Considerations

**API Server**: FastAPI with `gunicorn --workers 4 --worker-class uvicorn.workers.UvicornWorker` for horizontal scaling. Stateless — any instance can handle any request.

**Simulator/Worker**: Single instance is sufficient for the simulation workload. For production, use a proper message queue (Kafka, SQS) instead of the simulator.

**PostgreSQL**: The IVFFlat indexes (`lists=100` for runbook_chunks, `lists=50` for long_term_memory) provide good performance up to ~1M rows. For larger tables, consider upgrading to HNSW indexes (pgvector ≥ 0.5).

**LLM Costs**: With Gemini Flash on the free tier, development costs nothing. If you move to a paid tier, budget roughly $0.001–0.005 per incident (parsing + classification + RAG evaluation + decision + judge). A local 4B model costs nothing but is slower and produces the numbers you should not report.

### Docker Production Build

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

---

## 22. Troubleshooting

### API unhealthy: `DB unavailable: connection refused`

The `api` (and `simulator`) containers use the Docker Compose service name `postgres` to reach the database, not `localhost`. The `docker-compose.yml` sets this explicitly via an `environment:` override:

```yaml
environment:
  DATABASE_URL: postgresql://aegis:supersecretpassword@postgres:5432/aegis
```

This overrides whatever `DATABASE_URL` is in `.env` for the containers. If you see the API health endpoint return `503 DB unavailable` with `connection refused`, confirm the override is present:

```bash
docker compose exec api env | grep DATABASE_URL
# Must show: ...@postgres:5432/...  (not localhost)
```

### PostgreSQL: `could not connect to server`

```bash
# Check if container is running
docker compose ps postgres

# Check initialization logs
docker compose logs postgres | tail -30

# Verify port binding
docker compose exec postgres pg_isready
```

### pgvector: `type "vector" does not exist`

The `CREATE EXTENSION IF NOT EXISTS vector` in `init.sql` requires the pgvector extension to be installed in the PostgreSQL image. The `docker-compose.yml` uses `pgvector/pgvector:pg16` which includes it. If using a standard `postgres:16` image, the extension must be installed manually.

### LLM: `RuntimeError: ..._API_KEY is not set`

The selected provider has no key. Either add the key for `LLM_PROVIDER`, or switch to a provider you already have:

```bash
python -c "from config.settings import settings; print(settings.llm_provider, settings.embedding_provider)"
```

```dotenv
# Fully local, no key:
LLM_PROVIDER=ollama
OLLAMA_MODEL=qwen3:4b
```

### RAG: `No results found` despite embedded runbooks

Check that the similarity threshold isn't too high for your embedding model:
```bash
# In .env, lower this:
RAG_SIMILARITY_THRESHOLD=0.60
```
`bge-small` scores are lower than hosted embeddings; `0.55` is the recommended default for it.

Also verify embeddings were actually stored:
```sql
SELECT COUNT(*), incident_type FROM runbook_chunks GROUP BY incident_type;
```

### LangGraph: `Circular import error`

All agent classes use lazy imports inside `_get_graph()` and `_get_registry()` methods. Do not import agent classes at module top level — always import inside functions.

### Streamlit: `API unavailable`

The dashboard reads `API_BASE_URL` from the environment. Ensure the FastAPI server is running on port 8000 and the variable is set:
```bash
API_BASE_URL=http://localhost:8000 streamlit run api/dashboard.py
```

---

## 23. Security Considerations

### Secrets Management

- Never commit `.env` to version control (it is in `.gitignore`)
- Use environment variables or a secrets manager for all API keys
- Rotate keys immediately if accidentally exposed

### SQL Injection

The pgvector retriever formats vector values directly into SQL strings because SQLAlchemy's parameterization does not support the `::vector` cast syntax. This is safe because:
1. The embedding vector is generated locally by the configured embedding model, not from user input
2. The values are validated as `list[float]` before formatting
3. The `_format_vector_sql()` helper enforces float casting on every element

All other SQL queries use SQLAlchemy `text()` with parameterized bindings (`:param` syntax).

### RBAC Safety Rules

The DecisionAgent has hard-coded safety rules that the LLM cannot override:
- Never recommend deleting production databases or storage
- Never recommend disabling authentication or RBAC
- payment-prod SEV-0: always require human approval before pod restarts
- When confidence < 0.60: always recommend human escalation

These rules are enforced in both the system prompt and post-processing Python code.

### API Authentication

The current implementation does not include API authentication (suitable for internal/demo use). For production deployment, add:
- API key authentication via FastAPI dependency injection
- Or OAuth2/JWT via `fastapi-users` or similar

---

## 24. Known Limitations and Future Roadmap

### Known Limitations

**Simulation vs. Real Kubernetes**: The log simulator generates synthetic logs that follow realistic patterns but do not come from a live cluster. In a real deployment, the simulator would be replaced by a log aggregation pipeline (Fluentd → Kafka → consumer).

**LLM Provider Lock-In**: Resolved. All agents call `build_chat_model()` from `aegis/llm/provider.py`, and RAG/memory call `build_embeddings()`. Switch providers with `LLM_PROVIDER` and `EMBEDDING_PROVIDER`; Gemini, Groq, Ollama, and any OpenAI-compatible server (vLLM, LM Studio, llama.cpp, OpenRouter, Together) are supported without code changes.

**Sequential Pipeline**: The LangGraph pipeline is sequential (parse → anomaly → classify → ...). For production, some stages could run in parallel (e.g., severity classification and correlation could proceed simultaneously).

**No Real Tool Execution**: The email, Slack, Notion, and ticket tools require real API credentials and will gracefully fail without them. The system logs the failure but continues — incidents are still recorded and evaluated.

**IVFFlat Approximate Search**: IVFFlat provides approximate (not exact) nearest-neighbor search. For small datasets (<10k rows), the approximation error is negligible. For large datasets, consider HNSW indexes for better recall.

### Future Roadmap

| Feature | Priority | Description |
|---------|----------|-------------|
| Real Kubernetes integration | High | Replace simulator with actual Fluentd/Fluent Bit log ingestion |
| HNSW indexes | Medium | Upgrade from IVFFlat to HNSW for better vector search recall |
| Multi-LLM support | Medium | Add Claude/Gemini backends via LangChain abstraction |
| Parallel graph execution | Medium | LangGraph parallel node execution for independent agents |
| Feedback loop | High | Use FAIL evaluations to automatically improve prompts |
| A/B prompt testing | Medium | Compare prompt versions using LangSmith experiments |
| Real-time dashboard | Medium | Replace Streamlit polling with WebSocket-based updates |
| Kubernetes CRD | Low | Define custom Kubernetes resources for incident management |
| Multi-cluster federation | Low | Cross-cluster incident correlation for distributed failures |
| Voice alerts | Low | PagerDuty/phone call integration for SEV-0 |

---

*AEGIS — Built with LangGraph, pgvector, and FastAPI.*
