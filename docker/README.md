# Docker Setup

This folder contains the `Dockerfile` and `init.sql` used by `docker-compose.yml` at the project root. Together they define how the entire AEGIS stack is built and run.

---

## Files

| File | Purpose |
|---|---|
| `Dockerfile` | Builds the shared Python image used by `api`, `simulator`, and `dashboard` |
| `init.sql` | Runs once on first PostgreSQL startup — creates all tables and extensions |

---

## How Dockerfile and docker-compose.yml Work Together

The Dockerfile is the **recipe** (how to build the image). The `docker-compose.yml` is the **run plan** (how many containers to run and with what config).

```
Dockerfile                          docker-compose.yml
──────────────────────────────      ──────────────────────────────────────────
Defines HOW to build the image  →   Defines HOW MANY containers to run + config

One image built once            →   Used by: api, simulator, dashboard (3×)
Default CMD: uvicorn            →   Each service overrides CMD with its own command
```

---

## What Happens on `docker compose up --build`

**Step 1 — Build** (Dockerfile runs once, produces one image):
```
python:3.12-slim
  → install gcc / g++ / libpq-dev (needed for psycopg2)
  → pip install hatchling
  → COPY entire project into /app
  → pip install -e . (all dependencies from pyproject.toml)
  → image ready
```

**Step 2 — Start in dependency order** (docker-compose.yml controls this):
```
postgres  (pgvector/pgvector image — no build needed)
    ↓ waits until pg_isready passes (healthcheck)
api  (built image → runs uvicorn)
    ↓ waits until GET /health returns 200 (healthcheck)
simulator  (built image → runs python -m log_simulator.simulator)
dashboard  (built image → runs streamlit)
```

---

## The Four Services

### `postgres`
- Uses the pre-built `pgvector/pgvector:pg16` image (not the Dockerfile)
- `init.sql` is mounted into `/docker-entrypoint-initdb.d/` — PostgreSQL runs it automatically on first start to create all tables
- Data is persisted in a named volume `postgres_data` so it survives restarts
- Port `5432` is exposed to the host for direct `psql` access

### `api`
- Built from the Dockerfile
- Runs: `uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload`
- `--reload` means any file edit on your local machine is instantly reflected (no rebuild)
- Port `8000` exposed → accessible at `http://localhost:8000`
- Has a healthcheck — `simulator` and `dashboard` wait for this to pass before starting

### `simulator`
- Same built image, different command: `python -m log_simulator.simulator`
- No port exposed — it's a background worker
- Waits for both `postgres` (healthy) and `api` (healthy) before starting
- Streams synthetic K8s logs, detects incidents, hands bundles to the Orchestrator Agent

### `dashboard`
- Same built image, different command: `streamlit run api/dashboard.py`
- Port `8501` exposed → accessible at `http://localhost:8501`

---

## Per-Service Command Overrides

The `docker-compose.yml` runs the same image three different ways:

| Service | Command | Port |
|---|---|---|
| `api` | `uvicorn api.main:app --reload` | `8000` |
| `simulator` | `python -m log_simulator.simulator` | none |
| `dashboard` | `streamlit run api/dashboard.py` | `8501` |

---

## Environment Variable Overrides

Each Python service loads `.env` via `env_file: .env`. However, `.env` uses `localhost` for local development, which breaks inside Docker where containers reach each other by **service name**, not `localhost`. The `environment:` block in docker-compose.yml overrides these values:

| Service | Variable | Value in `.env` | Override in docker-compose |
|---|---|---|---|
| `api` | `DATABASE_URL` | `localhost:5432` | `postgres:5432` |
| `simulator` | `DATABASE_URL` | `localhost:5432` | `postgres:5432` |
| `dashboard` | `API_BASE_URL` | `http://localhost:8000` | `http://api:8000` |

This means `.env` works for local development and docker-compose.yml works for Docker — no manual switching needed.

---

## The Volume Mount

All three Python containers share:
```yaml
volumes:
  - .:/app
```

This mounts your local project folder into `/app` inside every container. Any file you edit locally is immediately available inside the running containers. Combined with `--reload` on the API, code changes take effect without a rebuild.

---

## Full Architecture

```
Your machine (localhost)
│
├── :5432  ── postgres   (pgvector/pgvector image, init.sql creates schema)
├── :8000  ── api        (shared image, uvicorn, reads DB directly)
├── :8501  ── dashboard  (shared image, streamlit, calls api:8000)
│              simulator (shared image, no port, writes to DB, triggers orchestrator)
│
└── docker-compose network: aegis-network
    (all containers reach each other by service name)
```

---

## Common Commands

```bash
# Build and start everything
docker compose up --build

# Start in background
docker compose up -d

# Watch logs for a specific service
docker compose logs -f simulator
docker compose logs -f api

# Connect to PostgreSQL directly
docker compose exec postgres psql -U aegis -d aegis

# Index runbooks into pgvector (run after first startup)
docker compose exec api python -m rag.pipeline

# Stop everything
docker compose down

# Stop and delete the database volume (full reset)
docker compose down -v
```

> **Older volumes:** Postgres reads `POSTGRES_USER` / `POSTGRES_DB` only on first
> initialization. If a volume predates a change to those values, either reset it
> with `docker compose down -v` or rename the existing role and database to match
> `DATABASE_URL`.
