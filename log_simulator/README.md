# Log Simulator

Streams synthetic multi-cluster Kubernetes logs with realistic incident injection. Acts as the entry point for the entire AEGIS pipeline — it generates incidents and hands them off to the Orchestrator Agent.

---

## Components

| File | Class | Role |
|---|---|---|
| `simulator.py` | `KubernetesLogSimulator` | Main loop — orchestrates everything |
| `log_generator.py` | `LogGenerator` | Produces normal/healthy log entries |
| `event_generator.py` | `EventGenerator` | Produces K8s Event and audit log objects |
| `noise_injector.py` | `NoiseInjector` | Randomly inserts junk logs to mimic real streams |
| `../scenarios/scenario_engine.py` | `ScenarioEngine` | Picks and runs incident scenarios |

---

## How the Main Loop Works

On every iteration, `stream_logs()` randomly picks one of 5 clusters, then makes a weighted decision:

```
incident_probability (from settings, default 15%)
         │
         ├── YES → ScenarioEngine.pick_random_scenario() → generate_incident_stream()
         │         Returns 10–30 logs tagged with incident_id, incident_type, severity
         │
         └── NO  → LogGenerator.generate_normal_batch() (3–8 logs)
                   30% chance: add a node_metric entry
                   20% chance: add an ingress log
                   Then NoiseInjector.inject() adds ~30% extra noise entries
```

The 5 clusters simulated:
- `payment-prod`
- `customer-api-prod`
- `analytics-prod`
- `monitoring-cluster`
- `ml-serving-prod`

---

## Incident Detection — The 5-Log Threshold

The simulator accumulates logs per `incident_id` in memory. When 5 logs arrive for the same incident, it fires the Orchestrator Agent:

```python
if len(self.active_incidents[incident_id]["logs"]) >= 5:
    bundle = self.active_incidents.pop(incident_id)
    asyncio.create_task(orchestrator.handle_incident(bundle))
```

The bundle sent to the orchestrator contains `incident_id`, `cluster`, `started_at`, and all 5+ raw log dicts. From here, the full 10-agent LangGraph pipeline takes over.

---

## Database Persistence

Every log with an `incident_id` is upserted into the `incidents` table via `_persist_log()`:

- **First log** → `INSERT` with `status = 'open'`, `raw_logs = [log]`
- **Subsequent logs** → `ON CONFLICT DO UPDATE` appends to the `raw_logs` JSONB array

**Why persist here?**
The simulator owns the `INSERT`. The 10-agent pipeline owns subsequent `UPDATE`s (adding `root_cause`, `severity_score`, changing `status`). The API and dashboard only do `SELECT`s. All three layers talk through the same `incidents` table row.

Logs without `incident_id` (normal traffic + noise) are never persisted.

---

## The 14 Incident Scenarios

Weighted by probability in `scenarios/scenario_engine.py`:

| Incident Type | Weight | Frequency |
|---|---|---|
| CrashLoopBackOff | 15 | Most common |
| OOMKilled | 12 | Common |
| APILatencySpike | 12 | Common |
| CPUThrottling | 10 | Common |
| DBTimeout | 10 | Common |
| MemoryLeak | 10 | Common |
| PodEviction | 9 | Moderate |
| DiskPressure | 8 | Moderate |
| ServiceMeshNetworkIssue | 8 | Moderate |
| DNSResolutionFailure | 7 | Less common |
| RBACUnauthorized | 5 | Rare |
| HelmRollbackFailure | 5 | Rare |
| CascadingFailure | 4 | Rare |
| APIServerDegradation | 3 | Rarest |

Each scenario class (e.g. `scenarios/crashloop.py`) implements `generate_logs()` returning a time-ordered list of logs with realistic messages and all incident fields pre-set.

---

## Noise Injection

`NoiseInjector` adds ~30% extra entries that look like real control-plane chatter (GC output, etcd compaction, certificate rotation, Prometheus scrapes, etc.). These entries have `incident_id = None` so they are:

- Never persisted to the database
- Filtered out downstream by the `LogParserAgent`
- Designed to test whether the AI correctly ignores irrelevant signals

---

## Configuration

All values are set in `.env` and read via `config/settings.py`:

| Setting | Default | Effect |
|---|---|---|
| `INCIDENT_PROBABILITY` | `0.15` | 15% of loop iterations produce an incident |
| `NOISE_RATIO` | `0.30` | 30% extra noise entries injected per batch |
| `LOG_STREAM_INTERVAL_SECONDS` | `2.0` | Pause between each loop cycle |

---

## Running

Always run via Docker Compose so the simulator can reach the `postgres` container by its service name:

```bash
docker compose up -d
docker compose logs -f simulator
```

Running `python -m log_simulator.simulator` locally will fail with `simulator.persist_failed` because there is no PostgreSQL on `localhost:5432` — only the Docker container has one.
