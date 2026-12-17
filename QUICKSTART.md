# AEGIS — Quick Start

This file covers every way to run the project — from the full Docker stack to individual components locally.

---

## Prerequisites

Before running anything, create a `.env` file at the project root. At minimum you need one LLM provider:

```bash
# Required — pick one provider
LLM_PROVIDER=gemini
GEMINI_API_KEY=...

# Embeddings run locally by default; no API key needed.
EMBEDDING_PROVIDER=local

# Required — PostgreSQL connection
DATABASE_URL=postgresql://aegis:supersecretpassword@localhost:5432/aegis
POSTGRES_PASSWORD=supersecretpassword

# Optional — local model instead of a cloud provider
# LLM_PROVIDER=ollama
# OLLAMA_MODEL=qwen3:4b

# Optional — notifications (system works without these)
NOTION_API_KEY=
NOTION_INCIDENT_DATABASE_ID=
SENDGRID_API_KEY=
SLACK_BOT_TOKEN=

# Optional — LangSmith tracing
LANGCHAIN_API_KEY=
LANGCHAIN_PROJECT=aegis-prod
```

> Inside Docker, `DATABASE_URL` is automatically overridden to use the `postgres` service name. The `localhost` value in `.env` is only used when running locally.

---

## Option 1 — Full Stack via Docker (Recommended)

Runs everything: PostgreSQL, API, simulator, and dashboard in one command.

```bash
# Build images and start all 4 services
docker compose up --build

# Or start in background
docker compose up -d --build
```

After startup (takes ~30s for all health checks to pass):

| Service | URL |
|---|---|
| API | http://localhost:8000 |
| API Docs (Swagger) | http://localhost:8000/docs |
| Dashboard | http://localhost:8501 |
| PostgreSQL | localhost:5432 |

**First run only — index the runbooks:**

```bash
docker compose exec api python -m rag.pipeline
```

This loads the 6 runbooks into pgvector. Without this step, RAG retrieval returns empty results.

---

## Option 2 — Makefile Shortcuts

The Makefile wraps the most common commands:

```bash
make help            # Print all available commands

make docker-up       # docker compose up -d --build (+ waits for postgres)
make docker-down     # docker compose down -v (removes volumes too)

make embed-runbooks  # Index runbooks into pgvector
make run-api         # Start FastAPI with hot reload (local, no Docker)
make run-simulator   # Start log simulator (local, no Docker)
make run-evaluation  # Run the AI Judge evaluation suite

make test            # Run pytest with coverage report
make lint            # Run ruff + mypy
make install         # pip install -e .
make dev-install     # pip install -e ".[dev]"
make clean           # Remove __pycache__, .pyc, build artifacts
```

---

## Option 3 — Individual Services Locally

For development — run only the component you're working on while using Docker for the rest.

### Prerequisite: start PostgreSQL in Docker

```bash
docker compose up -d postgres
```

### FastAPI server

```bash
pip install -e .
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload --log-level info
```

### Log Simulator

```bash
python -m log_simulator.simulator
```

### Streamlit Dashboard

```bash
streamlit run api/dashboard.py --server.port 8501
```

### Index Runbooks (RAG pipeline)

```bash
python -m rag.pipeline
```

### Evaluation Suite

```bash
python -m evaluation.run_evaluation
```

---

## Option 4 — Partial Docker Stack

Run only the services you need. Useful when developing a specific component.

```bash
# Only PostgreSQL + API (no simulator, no dashboard)
docker compose up postgres api

# Only PostgreSQL (manage everything else locally)
docker compose up postgres

# Watch logs for a specific service
docker compose logs -f simulator
docker compose logs -f api
```

---

## Option 5 — Run Tests

```bash
# Install dev dependencies first
pip install -e ".[dev]"

# Run full test suite with coverage
pytest tests/ -v --cov=. --cov-report=term-missing

# Run a specific test file
pytest tests/test_agents.py -v
pytest tests/test_rag.py -v
pytest tests/test_scenarios.py -v
pytest tests/test_evaluation.py -v

# Or via Makefile
make test
```

Tests use mocks and do not require a running PostgreSQL, an API key, or any network access.

---

## Option 6 — Trigger an Incident Manually

Once the stack is running, you can trigger an incident without waiting for the simulator:

```bash
# Via curl
curl -X POST http://localhost:8000/api/v1/incidents/trigger \
  -H "Content-Type: application/json" \
  -d '{"cluster": "payment-prod", "incident_type": "CrashLoopBackOff"}'

# Via Swagger UI
open http://localhost:8000/docs
# Navigate to POST /api/v1/incidents/trigger
```

---

## Option 7 — Test RAG Retrieval

Check whether runbooks have been indexed and test similarity search:

```bash
# Via curl
curl "http://localhost:8000/api/v1/rag/search?query=pod+crashing+OOMKilled&top_k=3"

# Trigger re-indexing via API
curl -X POST http://localhost:8000/api/v1/rag/embed
```

---

## Startup Order (Important)

Services must start in this order — Docker handles this automatically via `depends_on` and health checks:

```
postgres  (pg_isready must pass)
    ↓
api       (GET /health must return 200)
    ↓
simulator + dashboard  (start in parallel after api is healthy)
```

When running locally, start them in the same order manually.

---

## Useful Database Commands

```bash
# Connect to PostgreSQL directly
docker compose exec postgres psql -U aegis -d aegis

# Check what's in the incidents table
docker compose exec postgres psql -U aegis -d aegis \
  -c "SELECT incident_id, cluster_name, severity, workflow_status FROM incidents ORDER BY created_at DESC LIMIT 10;"

# Check runbook chunks (confirm RAG was indexed)
docker compose exec postgres psql -U aegis -d aegis \
  -c "SELECT runbook_id, COUNT(*) as chunks FROM runbook_chunks GROUP BY runbook_id;"

# Check long-term memory
docker compose exec postgres psql -U aegis -d aegis \
  -c "SELECT cluster_name, COUNT(*) FROM long_term_memory GROUP BY cluster_name;"
```

---

## Reset Everything

```bash
# Stop all services and delete the database volume (full wipe)
docker compose down -v

# Rebuild from scratch
docker compose up --build
docker compose exec api python -m rag.pipeline
```

---

## API Endpoints Reference

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Health check |
| `GET` | `/docs` | Swagger UI |
| `GET` | `/api/v1/incidents` | List incidents (supports filtering) |
| `GET` | `/api/v1/incidents/{id}` | Get single incident by ID |
| `POST` | `/api/v1/incidents/trigger` | Manually trigger an incident |
| `GET` | `/api/v1/clusters` | List all clusters |
| `GET` | `/api/v1/clusters/{name}` | Cluster status + incident history |
| `GET` | `/api/v1/evaluation/summary` | AI Judge evaluation metrics |
| `GET` | `/api/v1/evaluation/records` | List evaluation records |
| `POST` | `/api/v1/rag/embed` | Re-index runbooks into pgvector |
| `GET` | `/api/v1/rag/search` | Test RAG retrieval with a query |
| `GET` | `/api/v1/metrics` | Platform-wide metrics summary |
