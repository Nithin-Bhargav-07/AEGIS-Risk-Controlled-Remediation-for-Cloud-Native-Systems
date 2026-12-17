# RAG — Retrieval-Augmented Generation

This folder is the **runbook knowledge base system**. It has two purposes that happen at different times:

1. **Indexing time** — load runbooks from disk, chunk them, embed them, store in PostgreSQL
2. **Query time** — when an incident fires, find the most relevant runbook chunks using vector similarity

---

## Files

| File | Purpose |
|---|---|
| `pipeline.py` | **Entry point** — indexes all runbooks into PostgreSQL. Run once on setup. |
| `retriever.py` | Cosine similarity search against stored chunks. Called per incident. |
| `relevance_evaluator.py` | LLM-based quality check — decides if retrieved chunks are sufficient. |
| `query_reformer.py` | Generates better queries when retrieval is insufficient. |
| `runbooks/` | Source `.md` runbooks — the knowledge the system searches against. |

---

## Entry Point

**`pipeline.py`** is the entry point, run once manually (or on deploy):

```bash
docker compose exec api python -m rag.pipeline
```

This indexes the runbooks so they are searchable. Without running this, `RAGRetrieverAgent` will always return zero results.

The `if __name__ == "__main__"` block at the bottom triggers the indexing:

```python
if __name__ == "__main__":
    pipeline = EmbeddingPipeline()
    asyncio.run(pipeline.run())
```

---

## `pipeline.py` — The Indexer

Does 5 things in sequence for each `.md` file in `rag/runbooks/`:

```
1. Read the .md file from disk
2. Extract YAML frontmatter (title, incident_type, severity_level)
3. Split into chunks (800 chars, 150 overlap, splits on markdown headers first)
4. Embed each chunk via BAAI/bge-small-en-v1.5 → 384-float vector
5. UPSERT into runbook_chunks table (idempotent — safe to re-run)
```

### Chunking strategy

The splitter uses markdown-aware separators in priority order:

```python
separators=["\n## ", "\n### ", "\n#### ", "\n\n", "\n", " "]
```

It tries to split on section headers before splitting on paragraphs or lines — so chunks tend to contain complete, semantically coherent sections rather than arbitrary character boundaries.

### Why `keep_separator=True`

Without this, `"\n## Diagnosis"` would become `"Diagnosis"` — the header marker is stripped. With it, the header stays in the chunk, so the LLM can see it's reading a section called `## Diagnosis` and not a floating paragraph.

### The 800/150 numbers

```
chunk_size=800    ← max characters in a chunk
chunk_overlap=150 ← last 150 chars of chunk N are repeated at the start of chunk N+1
```

The overlap exists because context at boundaries matters. If a runbook section says "as mentioned above, restart the pod", the chunk containing that line needs some of the "above" to make sense. The 150-char overlap carries that trailing context forward into the next chunk.

### In practice — a realistic split

A 2000-char runbook with two sections would produce:

```
Chunk 0: "## Diagnosis\nCheck restart count...\n..." (800 chars)
Chunk 1: "...last 150 chars of chunk 0...\n## Remediation\nStep 1..." (800 chars)
Chunk 2: "...last 150 chars of chunk 1...\nStep 3...\n" (remainder)
```

---

## Chunking Strategy — How It Compares

RecursiveCharacterTextSplitter is one of several chunking strategies. These operate at different layers of the RAG pipeline, so they are not always direct alternatives:

```
Document
    ↓  [1. CHUNKING STRATEGY]   — how you split text into pieces
Chunks stored in DB
    ↓  [2. INDEX STRUCTURE]     — how you organize vectors for fast lookup
Search index
    ↓  [3. SIMILARITY SEARCH]   — how you find nearest neighbors
Retrieved chunks
```

**RecursiveCharacter** is layer 1. **Hierarchical** is also layer 1. **ANNOY** is layers 2–3. You could use Hierarchical chunking *and* ANNOY together — they don't compete.

### Hierarchical Chunking vs RecursiveCharacter

**RecursiveCharacter** (used here) produces **flat chunks** — all the same size, stored independently:

```
Doc → [Chunk 0] [Chunk 1] [Chunk 2] [Chunk 3]
```

**Hierarchical chunking** produces **parent-child chunks** at multiple granularities:

```
Doc → [Section A]              ← large parent chunk (~2000 chars)
           ↓
      [Para A1] [Para A2]      ← small child chunks (~200 chars)
```

At query time you search the **small chunks** (more precise matches) but return the **parent chunk** to the LLM (more context). This solves a known problem: small chunks match well but lack context; large chunks have context but match poorly.

AEGIS uses flat RecursiveCharacter — simpler to implement, and runbooks are already short focused documents so the context loss at chunk boundaries is minimal.

### ANNOY — A Different Layer Entirely

ANNOY (Approximate Nearest Neighbors Oh Yeah, built by Spotify) is not a chunking strategy. It solves a different problem: with millions of stored vectors, an exact cosine similarity scan is too slow.

ANNOY builds a **forest of random binary trees** at index time:

```
Pick a random hyperplane → split vectors into two groups
    ↓
Pick another random hyperplane → split each group again
    ↓
Repeat until groups are small enough
    ↓
At query time: traverse the tree, compare ~1000 vectors instead of 1M
```

The tradeoff: it's *approximate* — it might miss the true nearest neighbor occasionally, but it's 100–1000x faster than exact scan.

AEGIS uses **pgvector with exact scan** instead — with only a few hundred runbook chunks, exact scan is fast enough. ANNOY becomes relevant at >100k vectors.

### Comparison Table

| | RecursiveCharacter | Hierarchical | ANNOY |
|---|---|---|---|
| **Layer** | Chunking | Chunking | Vector index + search |
| **What it does** | Splits text by separator priority | Splits into parent + child levels | Builds tree index for fast ANN search |
| **Tradeoff** | Simple, flat, no parent context | Better context, more complex storage | Fast but approximate |
| **Used here** | Yes | No | No (pgvector exact scan) |
| **When to upgrade** | Usually sufficient | When chunks lose boundary context | When you have >100k vectors |

---

### Idempotency

Chunk IDs are derived from the filename and chunk index:

```python
chunk_id = SHA256(f"{filename}:{chunk_index}")[:24]
```

Re-running `pipeline.py` does `INSERT ... ON CONFLICT (id) DO UPDATE` — it updates existing chunks in place rather than creating duplicates. Safe to run as many times as needed.

### Metadata extraction

Each chunk stores metadata from the runbook's YAML frontmatter. If the frontmatter is missing or incomplete, `pipeline.py` infers `incident_type` from the filename using `INCIDENT_TYPE_MAP`:

```python
INCIDENT_TYPE_MAP = {
    "crashloop": "CrashLoopBackOff",
    "oomkilled": "OOMKilled",
    "api_latency": "APILatencySpike",
    "db_timeout": "DBTimeout",
    ...
}
```

---

## `retriever.py` — The Search Engine

Called by `RAGRetrieverAgent` during every incident. It takes a natural language query and returns the most relevant runbook chunks.

### How it works

```
1. Embed the query string via BAAI/bge-small-en-v1.5 → 384-float vector
2. Run cosine similarity against all stored chunks:
       score = 1 - (embedding <=> query_vector)
3. Filter out chunks below similarity_threshold (default 0.70)
4. Optionally filter by incident_type, severity_level, or cluster_scope
5. Return top_k chunks (default 5) ordered by similarity score
```

### Similarity scoring

pgvector's `<=>` operator computes cosine distance. The retriever converts it to similarity:

```
similarity_score = 1 - cosine_distance
```

- `1.0` = perfect match
- `0.7` = threshold (chunks below this are excluded)
- `0.0` = completely unrelated

### Metadata filters

When called with filters, the WHERE clause narrows results before the similarity threshold is applied:

| Filter | Effect |
|---|---|
| `incident_type` | Only returns chunks tagged for that incident type |
| `severity_level` | Only returns chunks for that severity |
| `cluster_scope` | Returns chunks for that cluster OR cluster-agnostic chunks (NULL) |

---

## `relevance_evaluator.py` — The Quality Judge

After retrieval, this asks the LLM whether the returned chunks are actually useful for the specific incident. It is the decision gate in the multi-hop loop.

### What it returns

```json
{
  "scores": [0.9, 0.7, 0.4],
  "sufficient": true,
  "missing_context": "",
  "coverage_assessment": "Covers restart diagnosis and container log commands"
}
```

- **`scores`** — per-chunk relevance (0.0–1.0), scored by the LLM
- **`sufficient`** — if `true`, the loop stops; if `false`, another hop is triggered
- **`missing_context`** — what the LLM says is still missing (fed into query reformer)
- **`coverage_assessment`** — which aspects of the incident are already well covered

### Scoring rubric

| Score | Meaning |
|---|---|
| `1.0` | Directly addresses this incident with actionable kubectl/ops commands |
| `0.8` | Highly relevant, covers the incident type broadly |
| `0.6` | Somewhat relevant, partially applicable |
| `0.4` | Marginally relevant, tangential |
| `0.0` | Irrelevant |

---

## `query_reformer.py` — The Query Fixer

When the evaluator says the chunks are not sufficient, the reformer generates **3 improved queries** targeting different angles of what's missing. Those new queries go back into the retriever for the next hop.

### Example

```
Original query: "CrashLoopBackOff"
Missing context: "no restart diagnosis commands, no backoff timing info"

Reformulated queries:
  1. "kubectl describe pod CrashLoopBackOff restart count exit codes"
  2. "Kubernetes exponential backoff restart limits diagnosis runbook"
  3. "CrashLoopBackOff application crash container logs diagnosis"
```

Each query targets a different aspect so the three retrieval attempts cover different parts of the problem space.

---

## Multi-Hop Flow — How All 4 Connect

```
RAGRetrieverAgent
    ↓
retriever.retrieve(query)
    ↓ returns chunks
relevance_evaluator.evaluate(chunks, incident_type, severity, cluster)
    ↓
    ├─ sufficient: true  → stop, return chunks to agent
    │
    └─ sufficient: false
           ↓ missing_context
        query_reformer.reformulate(original_query, missing_context, incident_type)
           ↓ returns 3 better queries
        retriever.retrieve(new_query)   ← hop 2
           ↓ evaluate again
           ├─ sufficient: true  → stop
           └─ sufficient: false → hop 3 (max hops = RAG_MAX_RETRIEVAL_HOPS, default 3)
                  ↓
               give up — use best chunks found so far
```

The agent always returns something — it never blocks the pipeline waiting for a perfect retrieval.

---

## The 6 Runbooks

Only 6 of the 14 scenario types have runbooks in `rag/runbooks/`:

| Runbook File | Covers |
|---|---|
| `crashloop_runbook.md` | CrashLoopBackOff |
| `oomkilled_runbook.md` | OOMKilled |
| `db_timeout_runbook.md` | DBTimeout |
| `disk_pressure_runbook.md` | DiskPressure |
| `api_latency_runbook.md` | APILatencySpike |
| `rbac_runbook.md` | RBACUnauthorized |

The other 8 incident types (CascadingFailure, MemoryLeak, DNSResolutionFailure, CPUThrottling, PodEviction, ServiceMeshNetworkIssue, HelmRollbackFailure, APIServerDegradation) have **no runbook**. For those incidents, the retriever returns empty results and `RAGRetrieverAgent` falls back to pure LLM reasoning with no retrieved context.

### Adding a new runbook

1. Create `rag/runbooks/your_scenario_runbook.md`
2. Add YAML frontmatter at the top:
   ```yaml
   ---
   title: Your Scenario Runbook
   incident_type: YourIncidentType
   severity_level: SEV-2
   cluster_scope: null
   ---
   ```
3. Re-run `docker compose exec api python -m rag.pipeline` to index it

---

## Configuration

RAG behaviour is controlled by settings in `config/settings.py`:

| Setting | Default | Effect |
|---|---|---|
| `RAG_CHUNK_SIZE` | `800` | Max characters per chunk |
| `RAG_CHUNK_OVERLAP` | `150` | Overlap between consecutive chunks |
| `RAG_TOP_K` | `5` | Chunks returned per retrieval |
| `RAG_SIMILARITY_THRESHOLD` | `0.55` | Minimum cosine similarity to include a chunk |
| `RAG_MAX_RETRIEVAL_HOPS` | `3` | Max multi-hop iterations before giving up |
| `LOCAL_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local FastEmbed model for both indexing and querying |
