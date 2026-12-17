# API

This folder contains two interfaces to the AEGIS system — a FastAPI server and a Streamlit dashboard — plus the Pydantic models that define their data shapes.

```
api/
├── main.py       ← FastAPI server — 11 HTTP endpoints, port 8000
├── dashboard.py  ← Streamlit UI — 5 pages, talks to main.py over HTTP
└── models.py     ← Pydantic models — request/response schemas
```

The API and dashboard are two completely separate processes. The dashboard never touches the database directly — it calls `main.py` over HTTP. `main.py` owns all DB access.

---

## `main.py` — The FastAPI Server

Runs on port `8000`. Does three things at startup:

1. Configures LangSmith tracing if `LANGCHAIN_API_KEY` is set in `.env`
2. Logs the startup event via structlog
3. Creates a single shared SQLAlchemy engine used by all endpoints

CORS is wide open (`allow_origins=["*"]`) so the Streamlit dashboard on port `8501` can call it freely.

Interactive API docs are available at:
- **Swagger UI** — http://localhost:8000/docs
- **ReDoc** — http://localhost:8000/redoc

---

## The 11 Endpoints

### Health

| Method | Path | What it does |
|---|---|---|
| `GET` | `/health` | Runs `SELECT 1` against PostgreSQL. Returns `503` if DB is unreachable. Used by the Docker healthcheck to gate simulator and dashboard startup |

### Incidents

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/v1/incidents` | Lists incidents with 4 optional filters: `cluster`, `severity`, `status`, `incident_type`. Supports pagination via `limit` (max 500) and `offset`. Returns total count + items |
| `GET` | `/api/v1/incidents/{id}` | Returns the full row for a single incident. Returns `404` if not found |
| `POST` | `/api/v1/incidents/trigger` | Manually fires an incident without the simulator. Accepts `cluster` and optional `incident_type`. Generates logs via ScenarioEngine then calls `orchestrator.handle_incident()` via `asyncio.create_task()` — fires and returns immediately without waiting for the pipeline to complete |

The trigger endpoint is the primary way to test the system manually:

```bash
curl -X POST http://localhost:8000/api/v1/incidents/trigger \
  -H "Content-Type: application/json" \
  -d '{"cluster": "payment-prod", "incident_type": "CrashLoopBackOff"}'

# Response:
# {
#   "incident_id": "INC-MANUAL-A1B2C3D4",
#   "cluster": "payment-prod",
#   "incident_type": "CrashLoopBackOff",
#   "logs_generated": 7,
#   "status": "orchestration_triggered"
# }
```

### Clusters

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/v1/clusters` | JOINs `cluster_registry` + `incidents` + `evaluation_records` in a single query. Returns each cluster with total incidents, open incidents, SEV-0/1 counts, and average AI Judge score |

### Evaluation

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/v1/evaluation/summary` | Aggregates all `evaluation_records` — returns averages for all 8 scoring dimensions plus pass/fail counts |
| `GET` | `/api/v1/evaluation/records` | Returns the last N evaluation records ordered by most recent. Default limit 20, max 200 |

### RAG

| Method | Path | What it does |
|---|---|---|
| `POST` | `/api/v1/rag/embed` | Triggers the full `EmbeddingPipeline.run()` — indexes all runbooks into pgvector. Equivalent to running `python -m rag.pipeline` |
| `GET` | `/api/v1/rag/search` | Tests retrieval live. Takes `query`, `top_k`, `similarity_threshold`, and optional `incident_type` filter. Returns ranked chunks with similarity scores |

```bash
# Test RAG retrieval
curl "http://localhost:8000/api/v1/rag/search?query=pod+crashing+exit+code+1&top_k=3&similarity_threshold=0.5"
```

### Metrics

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/v1/metrics` | Runs 4 queries: incident totals by status, breakdown by severity, top 10 by incident type, breakdown by cluster. Returns everything in one response |

---

## `models.py` — Pydantic Schemas

Defines the request and response shapes. These drive the Swagger UI documentation and provide type validation.

| Model | Purpose |
|---|---|
| `IncidentCreate` | Input to create an incident — cluster, type, logs |
| `IncidentResponse` | Full incident record shape (17 fields including severity_score, confidence, remediation_taken) |
| `EvaluationResponse` | Full evaluation record shape — all 8 scoring dimensions |
| `ClusterStatus` | Cluster summary with incident counts |
| `TriggerIncidentRequest` | Body for `POST /trigger` — cluster + optional incident_type |
| `EmbedRunbooksRequest` | Optional `runbooks_dir` override for the embed endpoint |
| `MetricsSummary` | Shape of the `/metrics` response |

---

## `dashboard.py` — The Streamlit UI

Runs on port `8501`. All data comes via HTTP calls to `main.py` using the `requests` library. No direct database access anywhere in this file.

`API_BASE` points to the FastAPI server:

```python
API_BASE = os.getenv("API_BASE_URL", "http://localhost:8000")
```

Inside Docker this is overridden to `http://api:8000` via docker-compose environment variables.

### The `fetch()` Helper

Every page uses a single shared helper that returns `None` on any failure:

```python
def fetch(endpoint: str, params: dict = None):
    try:
        resp = requests.get(f"{API_BASE}{endpoint}", params=params, timeout=10)
        if resp.ok:
            return resp.json()
    except Exception:
        pass
    return None
```

Every page handles `None` gracefully with `st.info("No data available")` — the dashboard never crashes when the API is down.

### Sidebar — Always Visible

- Navigation radio to switch between the 5 pages
- **Trigger Test Incident** button — fires `POST /api/v1/incidents/trigger` for `customer-api-prod`
- **Embed Runbooks** button — fires `POST /api/v1/rag/embed` and shows chunks indexed count

### The 5 Pages

**📊 Overview** — calls `/api/v1/metrics` and `/api/v1/evaluation/summary`
- 4 headline metrics: Total / Open / Active / Resolved incident counts
- Bar chart: Incidents by Severity
- Bar chart: Incidents by Cluster
- 4 AI Judge metrics: Avg Score / Pass Rate / Pass count / Fail count

**🚨 Incidents** — calls `/api/v1/incidents` with live filters
- 3 filter dropdowns: Severity, Status, Cluster — each updates the API query
- Dataframe: incident_id, cluster, type, severity, status, root_cause, created_at

**🤖 AI Judge** — calls `/api/v1/evaluation/summary` and `/api/v1/evaluation/records`
- 4 headline metrics: total evaluations, overall score, remediation quality, hallucination risk
- Bar chart of 4 dimension scores (Severity Correctness, Retrieval Relevance, Remediation Quality, Operational Safety)
- Dataframe of last 20 evaluation records with all scores

**🔍 RAG Explorer** — calls `/api/v1/rag/search`
- Text input for a free-form retrieval query
- Controls: incident type dropdown, top_k slider (1–20), similarity threshold slider (0.0–1.0)
- Results shown as expandable cards with runbook title, similarity score, incident type, chunk index, and raw content text

**🏗 Clusters** — calls `/api/v1/clusters`
- One expandable card per cluster, coloured by criticality (🔴 CRITICAL / 🟠 HIGH / 🟡 MEDIUM / 🟢 LOW)
- Shows: Total Incidents, Open, SEV-0 count, SEV-1 count, avg AI Judge score as a progress bar

---

## How the Two Services Relate

```
Browser
    ↓  :8501
dashboard.py  (Streamlit)
    ↓  HTTP — requests.get / requests.post
main.py  (FastAPI)  :8000
    ↓  SQLAlchemy
PostgreSQL  :5432
```

The dashboard is a pure HTTP client. It has no knowledge of the database schema or connection string. This separation means you can replace the dashboard with any other frontend without touching the API or DB layer.

---

## Running

```bash
# Both services via Docker (recommended)
docker compose up -d

# API only (local)
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload

# Dashboard only (local, needs API running)
streamlit run api/dashboard.py --server.port 8501
```

Access points:

| Interface | URL |
|---|---|
| API | http://localhost:8000 |
| Swagger UI | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Dashboard | http://localhost:8501 |
