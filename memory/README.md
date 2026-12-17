# Memory

This folder contains two distinct memory systems. They solve completely different problems and are used at different points in the pipeline.

```
memory/
├── short_term.py   ← ephemeral per-incident state, TTL-based, expires in 1 hour
└── long_term.py    ← permanent operational history, vector-searchable across all incidents
```

---

## Short-Term Memory (`short_term.py`)

**What it is:** A PostgreSQL-backed scratch pad for the current incident's workflow state.

**DB table:** `short_term_memory (session_id, state_key, state_value JSONB, expires_at)`

**Used by:** OrchestratorAgent only — called once at the start of every incident.

### What it does

```python
# At the START of every incident — before the LangGraph pipeline runs
await self.short_term.store(incident_id, "workflow_state", initial_state)
```

It stores a snapshot of the initial workflow state the moment an incident arrives. After that, the LangGraph `MemorySaver` checkpointer takes over for in-flight state. The short-term entry expires after 1 hour (configurable via `SHORT_TERM_TTL_SECONDS`).

### Why it exists

It gives you a queryable record of what the system *intended* to do at the start of an incident — useful for debugging if the pipeline crashes mid-run. You can query `short_term_memory` directly to see what raw state the orchestrator received before anything was processed.

### Methods

| Method | What it does |
|---|---|
| `store(session_id, state_key, state_value)` | Inserts a state entry with a TTL expiry timestamp |
| `retrieve(session_id, state_key)` | Returns the latest non-expired entry for a key |
| `get_session_state(session_id)` | Returns all non-expired keys for a session |
| `cleanup_expired()` | Deletes rows past their `expires_at` — not yet called on a schedule |

---

## Long-Term Memory (`long_term.py`)

**What it is:** A permanent, vector-searchable history of every resolved incident — what happened, what was done, and whether it worked.

**DB table:** `long_term_memory (incident_id, cluster_name, memory_type, content, embedding, metadata, success)`

**Used by two agents:** OrchestratorAgent (WRITE) and CorrelationAgent (READ).

### Write — OrchestratorAgent

Called at the **end of every completed incident**:

```python
await self.long_term.store_incident_resolution(
    incident_id, cluster, incident_type, severity,
    remediation=final_state["decision"],
    summary=final_state["incident_summary"],
    success=True
)
```

It builds a human-readable text summary of the resolution:

```
Incident: CrashLoopBackOff on cluster payment-prod (severity: SEV-1)
Root cause: Application exits immediately due to missing env var CONFIG_URL
Actions: ["restart_pod", "patch_deployment_env"]
Outcome: successful
Summary: Pod was restarting every 30s. Root cause identified as...
```

That text is embedded via `BAAI/bge-small-en-v1.5` (384-float vector) and stored alongside the full remediation metadata. Every completed incident becomes a searchable memory.

### Read — CorrelationAgent

Called **early in the pipeline (step 3 of 10)**, before any decision is made:

```python
historical = await self.long_term.search_similar_incidents(
    cluster=cluster, incident_type=incident_type, limit=8
)
```

It runs a cosine similarity search against all stored resolutions — finds up to 8 past incidents that semantically resemble the current one. Those results are passed to the LLM with the question:

> "Here is the current incident and 5 similar historical incidents. What patterns do you see? Did the previous fixes work? Is this spreading across clusters?"

The LLM returns:

| Field | Meaning |
|---|---|
| `pattern_matches` | Which past incidents match and why |
| `recurrence_count` | How many times this has happened before |
| `prior_fix_effectiveness` | Did past remediations actually work? |
| `cross_cluster_risk` | Is this spreading to other clusters? |

That context flows forward into `DecisionAgent` — so the system learns from history when deciding what to do next.

### Methods

| Method | What it does |
|---|---|
| `store_incident_resolution(...)` | Embeds and stores a completed incident resolution |
| `search_similar_incidents(cluster, incident_type, limit)` | Vector similarity search for historically similar incidents |
| `get_cluster_history(cluster, limit)` | Returns recent incident history for a cluster (no vector search — plain recency query) |

---

## The Full Flow

```
Incident fires
    ↓
OrchestratorAgent
    → short_term.store(incident_id, "workflow_state")     ← snapshot initial state

    → LangGraph pipeline starts
          ↓ step 3
          CorrelationAgent
              → long_term.search_similar_incidents()       ← READ past incidents
              → LLM analyses patterns
              → adds correlated_incidents to state
          ↓ ... pipeline continues (steps 4–9) ...
          ↓ step 10 (JudgeAgent completes)

    → pipeline finishes
    → long_term.store_incident_resolution()               ← WRITE this incident to memory
```

Every incident reads from history and then writes to it — so the system gets richer context over time.

---

## Long-Term Memory vs RAG

Both use pgvector cosine similarity but serve completely different purposes:

| | Long-Term Memory | RAG (`rag/retriever.py`) |
|---|---|---|
| **What's stored** | Past incident resolutions | Runbook documentation |
| **Written by** | OrchestratorAgent (after each incident) | `rag/pipeline.py` (manual, once) |
| **Read by** | CorrelationAgent | RAGRetrieverAgent |
| **Question answered** | "Have we seen this before?" | "What does the runbook say to do?" |
| **Grows over time** | Yes — every incident adds a record | No — static until runbooks are re-indexed |
| **Similarity threshold** | None — returns top N by similarity | 0.70 minimum score |

---

## Configuration

| Setting | Default | Effect |
|---|---|---|
| `SHORT_TERM_TTL_SECONDS` | `3600` | How long short-term entries live before expiring (1 hour) |
| `LONG_TERM_MAX_INCIDENTS` | `10000` | Max incidents stored (not yet enforced in code — informational) |
| `LOCAL_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local FastEmbed model used by long-term memory for both store and search |
