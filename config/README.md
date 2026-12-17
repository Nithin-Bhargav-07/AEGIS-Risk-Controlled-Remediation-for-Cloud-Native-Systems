# Config

This folder contains two files that together define the entire runtime configuration of AEGIS — one for application settings, one for cluster topology.

---

## Files

| File | Purpose |
|---|---|
| `settings.py` | Reads all environment variables from `.env` and exposes them as a typed Python object |
| `clusters.yaml` | Defines the 5 simulated clusters — their criticality, SLAs, teams, and workloads |

---

## `settings.py` — How It Works

`settings.py` uses **pydantic-settings** to read environment variables and validate them at startup. The entire application imports a single shared instance:

```python
from config.settings import settings

settings.gemini_api_key      # the Gemini key (or GROQ_API_KEY for Groq)
settings.database_url        # the PostgreSQL connection string
settings.incident_probability  # how often the simulator fires an incident
```

If a selected provider's API key is missing (e.g. `GEMINI_API_KEY` when `LLM_PROVIDER=gemini`), the app fails immediately with a clear validation error — no silent failures. The `mock` provider needs no keys.

### How pydantic-settings resolves values

Priority order (highest wins):

```
1. OS environment variables  (set by Docker Compose environment: block)
2. .env file                 (read by pydantic-settings via env_file=".env")
3. Field defaults            (defined in settings.py)
```

This is why the `environment:` overrides in `docker-compose.yml` work — they set `DATABASE_URL=postgres:5432` in the container's OS environment, which beats the `localhost:5432` value in `.env`.

### All Settings by Group

**LLM Providers**
| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `gemini` | `gemini`, `groq`, `ollama`, `openai_compatible`, or `mock` |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | unset / `gemini-2.5-flash` | Primary cloud provider |
| `GROQ_API_KEY` / `GROQ_MODEL` | unset / `llama-3.3-70b-versatile` | Fast fallback provider |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | `http://localhost:11434` / `qwen3:4b` | Local model, no API key |
| `OPENAI_COMPATIBLE_*` | Ollama endpoint | Any OpenAI-compatible-protocol server (vLLM, LM Studio, etc.) |

**Embeddings**
| Variable | Default | Purpose |
|---|---|---|
| `EMBEDDING_PROVIDER` | `local` | `local`, `gemini`, or `mock` |
| `EMBEDDING_DIMENSIONS` | `384` | Must match the pgvector schema |
| `LOCAL_EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local FastEmbed model |
| `GEMINI_EMBEDDING_MODEL` | `gemini-embedding-001` | Gemini embeddings |

**PostgreSQL**
| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | required | Full connection string — overridden in Docker to use service name |
| `POSTGRES_PASSWORD` | required | Database password |
| `POSTGRES_HOST/PORT/DB/USER` | localhost/5432/aegis/aegis | Individual components (used less frequently) |

**LangSmith Tracing**
| Variable | Default | Purpose |
|---|---|---|
| `LANGCHAIN_TRACING_V2` | `true` | Enable/disable LangSmith tracing |
| `LANGCHAIN_API_KEY` | `None` | LangSmith API key — tracing is skipped if not set |
| `LANGCHAIN_PROJECT` | `aegis-prod` | Project name in LangSmith UI |

**Notification Integrations** (all optional — skipped gracefully if not set)
| Variable | Default | Purpose |
|---|---|---|
| `NOTION_API_KEY` | `None` | Creates post-mortem pages in Notion |
| `NOTION_INCIDENT_DATABASE_ID` | `None` | Target Notion database |
| `SENDGRID_API_KEY` | `None` | Sends email alerts via SendGrid |
| `ALERT_EMAIL_FROM` | `alerts@aegis.internal` | Sender address |
| `ALERT_EMAIL_TO` | `oncall@aegis.internal` | On-call recipient |
| `SLACK_BOT_TOKEN` | `None` | Posts alerts to Slack |
| `SLACK_ALERT_CHANNEL` | `#k8s-incidents` | Target Slack channel |

**RAG (Retrieval-Augmented Generation)**
| Variable | Default | Purpose |
|---|---|---|
| `RAG_CHUNK_SIZE` | `800` | Max characters per runbook chunk |
| `RAG_CHUNK_OVERLAP` | `150` | Overlap between consecutive chunks |
| `RAG_TOP_K` | `5` | Number of chunks returned per retrieval |
| `RAG_SIMILARITY_THRESHOLD` | `0.55` | Minimum cosine similarity score to include a chunk |
| `RAG_MAX_RETRIEVAL_HOPS` | `3` | Max multi-hop retrieval iterations |

**Memory**
| Variable | Default | Purpose |
|---|---|---|
| `SHORT_TERM_TTL_SECONDS` | `3600` | How long short-term cache entries live (1 hour) |
| `LONG_TERM_MAX_INCIDENTS` | `10000` | Max incidents stored in long-term pgvector memory |

**Simulation**
| Variable | Default | Purpose |
|---|---|---|
| `LOG_STREAM_INTERVAL_SECONDS` | `2.0` | Pause between each simulator loop cycle |
| `INCIDENT_PROBABILITY` | `0.15` | 15% chance each loop cycle produces an incident |
| `NOISE_RATIO` | `0.30` | 30% extra noise log entries injected per batch |

**Application**
| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `development` | Environment label (logged at startup) |
| `APP_HOST` | `0.0.0.0` | API server bind address |
| `APP_PORT` | `8000` | API server port |
| `LOG_LEVEL` | `INFO` | structlog minimum level |

---

## `clusters.yaml` — How It Works

Defines the 5 simulated clusters. This is the reference config that controls how seriously the system treats each cluster when classifying incidents and deciding remediation urgency.

### The 5 Clusters

| Cluster | Criticality | Region | SLA | Alert Threshold |
|---|---|---|---|---|
| `payment-prod` | CRITICAL | us-east-1 | 99.999% | 2 min |
| `customer-api-prod` | HIGH | us-west-2 | 99.99% | 5 min |
| `monitoring-cluster` | HIGH | us-east-1 | 99.99% | 5 min |
| `ml-serving-prod` | HIGH | us-west-2 | 99.9% | 10 min |
| `analytics-prod` | MEDIUM | eu-west-1 | 99.9% | 15 min |

### Per-Cluster Fields

- **`business_criticality`** — CRITICAL / HIGH / MEDIUM / LOW — used by `SeverityClassifierAgent` to escalate severity (same incident type = SEV-1 on `payment-prod`, SEV-2 on `analytics-prod`)
- **`sla_uptime`** — the contractual uptime target, factored into judge scoring
- **`on_call_team`** — which team owns this cluster (payments-sre, platform-sre, data-sre, ml-platform-sre)
- **`alert_threshold_minutes`** — how quickly an alert must fire; used by the `JudgeAgent` to evaluate response time
- **`namespaces`** — the K8s namespaces that exist in this cluster
- **`workloads`** — each workload has a name, replica count, namespace, and type (Deployment or StatefulSet)

### How It Influences the AI Pipeline

```
clusters.yaml
    ↓  read by SeverityClassifierAgent
    ↓  payment-prod CRITICAL → bump severity one level up
    ↓
    ↓  read by JudgeAgent (evaluation)
    ↓  99.999% SLA + 2min threshold → strict scoring
    ↓
    ↓  read by scenarios/ (WORKLOAD_MAP in each scenario)
    ↓  each scenario picks the right workload per cluster
```

---

## How the Two Files Relate

`settings.py` controls **how the system behaves** (models, thresholds, intervals).
`clusters.yaml` controls **what the system knows about** (which clusters exist and how critical they are).

Together they are the only two places you need to change to tune the system's behaviour — everything else reads from them.
