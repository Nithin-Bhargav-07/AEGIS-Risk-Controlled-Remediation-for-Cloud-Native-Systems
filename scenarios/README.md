# Scenarios

Each file in this folder is a **scriptwriter** for a specific Kubernetes failure. It knows exactly what logs a real cluster would produce during that failure — in what order, at what timestamps, with what messages.

---

## Where Scenarios Fit in the Full Flow

```
scenarios/
    ↓  ScenarioEngine picks one (weighted random)
    ↓  scenario.generate_logs() returns 5–10 realistic log dicts
    ↓
log_simulator/simulator.py
    ↓  streams logs, accumulates 5 with same incident_id
    ↓  fires orchestrator.handle_incident(bundle)
    ↓
agents/orchestrator.py  (10-agent LangGraph pipeline)
    ↓  LogParserAgent reads the logs
    ↓  AnomalyDetectorAgent spots the signals
    ↓  SeverityClassifierAgent assigns SEV-0 through SEV-4
    ↓  RAGRetrieverAgent fetches the matching runbook
    ↓  DecisionAgent picks remediation tools
    ↓  ...pipeline continues to resolution
```

Scenarios are the **input factory** — everything downstream depends on the quality and realism of what they produce.

---

## Anatomy of a Scenario

Every scenario file follows the same structure:

### 1. Documented timeline in the docstring
```python
# T+0s    Pod starts, application crashes immediately (exit code 1)
# T+10s   Kubernetes restart #1 — BackOff starts
# T+60s   Restart count reaches 5 — CrashLoopBackOff state
# T+120s  Prometheus alert fires: KubePodCrashLooping
```
This mirrors exactly what you would see in a real production incident.

### 2. Cluster-aware severity
```python
self.severity = "SEV-1" if cluster == "payment-prod" else "SEV-2"
```
The same crash on `payment-prod` is more severe than on `analytics-prod` — matching real on-call triage logic.

### 3. Three types of log entries per scenario

| Log Type | What It Simulates |
|---|---|
| `application` | App stdout — stack traces, error messages, restart counts, memory metrics |
| `kubernetes_event` | K8s Event objects — `BackOff`, `OOMKilling`, `Evicted`, `FailedScheduling` |
| `prometheus_alert` | Prometheus firing alerts — `KubePodCrashLooping`, `KubeContainerOOMKilled` |

### 4. Shared `incident_id` across all logs
Every log produced by a scenario carries the same `incident_id`. This is how the simulator groups them into a bundle and how the `LogParserAgent` knows they all belong to one incident.

---

## The 14 Scenarios

| File | Incident Type | Default Severity | Weight |
|---|---|---|---|
| `cascading_failure.py` | CascadingFailure | SEV-0 | 4 |
| `api_server_degradation.py` | APIServerDegradation | SEV-0 | 3 |
| `db_timeout.py` | DBTimeout | SEV-1 | 10 |
| `crashloop.py` | CrashLoopBackOff | SEV-2 (SEV-1 on payment-prod) | 15 |
| `oomkilled.py` | OOMKilled | SEV-2 (SEV-1 on payment-prod) | 12 |
| `api_latency.py` | APILatencySpike | SEV-2 | 12 |
| `memory_leak.py` | MemoryLeak | SEV-2 | 10 |
| `cpu_throttling.py` | CPUThrottling | SEV-3 | 10 |
| `pod_eviction.py` | PodEviction | SEV-2 | 9 |
| `disk_pressure.py` | DiskPressure | SEV-2 | 8 |
| `service_mesh.py` | ServiceMeshNetworkIssue | SEV-2 | 8 |
| `dns_failure.py` | DNSResolutionFailure | SEV-2 | 7 |
| `rbac_unauthorized.py` | RBACUnauthorized | SEV-3 | 5 |
| `helm_rollback.py` | HelmRollbackFailure | SEV-2 | 5 |

Weight controls how often a scenario is picked. Higher weight = appears more frequently in the simulation stream. Total weight = 118 — so `CrashLoopBackOff` appears ~12.7% of the time and `APIServerDegradation` ~2.5%.

---

## Severity Levels

| Severity | Meaning | Example |
|---|---|---|
| SEV-0 | Full cluster / platform down | CascadingFailure, APIServerDegradation |
| SEV-1 | Critical service degraded | DBTimeout, CrashLoopBackOff on payment-prod |
| SEV-2 | Significant impact, not total | Most scenarios on non-critical clusters |
| SEV-3 | Minor degradation | CPUThrottling, RBACUnauthorized |
| SEV-4 | Informational / low impact | Rarely assigned by scenarios |

---

## Why Multi-Signal Logs Matter for the AI

Scenarios produce **correlated sequences** — not just one error message, but a realistic cascade: app crash → K8s event → Prometheus alert. This forces the AI agents to:

1. **Correlate** signals across log types rather than pattern-matching a single keyword
2. **Classify severity** based on cluster criticality and failure progression
3. **Retrieve the right runbook** — each scenario maps to a specific runbook in `runbooks/`
4. **Choose the right tools** — SEV-0 triggers email + Notion + incident ticket; SEV-3 may just log

---

## `scenario_engine.py`

The engine that manages scenario selection and execution:

```python
ScenarioEngine.pick_random_scenario(cluster)
    → random.choices(names, weights=SCENARIO_WEIGHTS)
    → returns an instantiated scenario with a fresh incident_id

ScenarioEngine.generate_incident_stream(scenario, cluster)
    → calls scenario.generate_logs()
    → returns the list of log dicts to the simulator
```

The `_get_registry()` method lazy-imports all 14 scenario classes to avoid circular imports at startup.

---

## Adding a New Scenario

1. Create `scenarios/your_scenario.py` with a class following the pattern above
2. Add `INCIDENT_TYPE`, `BASE_SEVERITY`, `WORKLOAD_MAP`, `__init__`, and `async generate_logs()`
3. Register it in `scenario_engine.py` — add to `_get_registry()` and `SCENARIO_WEIGHTS`
4. Add a matching runbook in `runbooks/` so the RAGRetrieverAgent can find remediation steps
