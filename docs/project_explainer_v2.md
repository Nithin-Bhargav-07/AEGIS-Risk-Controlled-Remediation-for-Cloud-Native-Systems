# AEGIS — Technical Explainer (v2)

**AEGIS** is a risk-controlled remediation and recovery-certification layer for cloud-native AIOps. It wraps an AIOps agent rather than replacing it: agents propose diagnoses and actions, deterministic safety components decide whether an action may proceed, and a statistical verifier certifies whether the service actually recovered.

> *Agents propose. Risk and policy decide. The verifier certifies.*

---

## 1. Problem

Cloud-native incidents generate a large volume of metrics, logs, and Kubernetes events. Existing AIOps agents focus on detection and diagnosis accuracy, and typically report an uncalibrated LLM confidence score. Three questions remain unanswered:

1. **Is the evidence good enough to act on?**
2. **Is the proposed action safe enough for this cluster?**
3. **Did the action actually restore the service?**

AEGIS makes each of these questions an explicit, auditable stage of the incident pipeline.

---

## 2. Design Principles

- **Agents propose; deterministic components decide.** No agent calls the remediation executor directly.
- **Abstention is a first-class outcome.** Poor evidence produces a `noop` action and human escalation, not a risky guess.
- **Evidence quality is measured, not assumed.** Fixed queries are replaced by provenance-aware evidence scoring and budgeted acquisition.
- **Risk is calibrated per cluster.** The safety budget is a policy input, not a prompt instruction.
- **Recovery is verified statistically.** Command exit codes and keyword matching are not accepted as proof of recovery.
- **Providers are interchangeable.** Gemini is the primary chat provider, Groq is the fallback, Ollama runs local models, any OpenAI-compatible-protocol server is supported, and a deterministic mock provider drives tests and CI.

---

## 3. Architecture

```
Alerts / Prometheus / Loki / Kubernetes Events
                    │
                    ▼
        Evidence Plane (aegis/telemetry, aegis/evidence)
        collectors · provenance · TTL · evidence schema
                    │
                    ▼
        OACG Evidence Gate (aegis/evidence)
        completeness · freshness · consistency · corroboration
        pass / acquire / abstain
          │ pass            │ acquire               │ abstain
          ▼                 ▼                       ▼
   Diagnosis Agent     Budgeted acquisition    noop + escalation
   (LangGraph)         (value of information)  (no diagnosis,
          │                 │                   no execution)
          ▼                 └──► re-score
   Planner / Decision Agent
          │
          ▼
   Conformal Risk Controller (aegis/risk)
   risk score · calibrated threshold · per-cluster ε
          │
          ▼
   Policy Engine (aegis/policy + OPA/Gatekeeper)
          │
          ▼
   Digital Twin (aegis/twin)
   simulated fault model · SLI sampling
          │
          ▼
   Remediation Engine / Executor
          │
          ▼
   SLO Verifier → Recovery Certificate + Audit + Outcome Memory
```

The LangGraph orchestration lives in `agents/orchestrator.py`. The evidence gate runs as a node immediately after log parsing and before diagnosis. When the gate does not return `pass`, the graph routes directly to summary and evaluation with a `noop` decision and escalation tools, skipping diagnosis and execution.

---

## 4. Contributions

### C1 — Observability-Aware Confidence Gate (OACG)

`aegis/evidence/quality.py` scores each evidence snapshot on four dimensions:

| Subscore | Meaning |
|---|---|
| Completeness | Fraction of expected signals present (weighted) |
| Freshness | Whether observations are within their TTL |
| Consistency | Agreement across independent observations |
| Corroboration | Independent-source support for the triage signal |

The overall score is a weighted geometric mean:

\[
Q = C^{0.35} \cdot F^{0.25} \cdot K^{0.20} \cdot R^{0.20}
\]

Thresholds produce one of three decisions:

- **`pass`** — `Q ≥ 0.70` and every dimension `≥ 0.50`
- **`acquire`** — `Q ≥ 0.40` and acquisition budget remains
- **`abstain`** — otherwise, or when no budget remains

`aegis/evidence/acquisition.py` selects additional queries by value of information per unit cost under explicit query and time budgets. `aegis/evidence/degradation.py` provides deterministic clean, degraded, and adversarial evidence conditions for evaluation.

### C2 — Action-Level Conformal Risk Control

`aegis/risk/risk_control.py` computes an action risk score from action severity, destructive or disruptive flags, cluster criticality, evidence quality, and diagnosis ambiguity. A split-conformal calibration selects a threshold such that the empirical unsafe rate stays within the cluster's budget `ε`:

| Cluster | ε |
|---|---:|
| `payment-prod` | 0.01 |
| `customer-api-prod` | 0.03 |
| `ml-serving-prod` | 0.03 |
| `analytics-prod` | 0.05 |
| `monitoring-cluster` | 0.05 |
| default | 0.05 |

The controller fails closed: an uncalibrated controller cannot approve a state-changing action. An adaptive update rule adjusts the operating threshold over time.

### C3 — Digital-Twin Recovery Certification

`aegis/twin/verify.py` replaces keyword matching with a statistical verification procedure. `SimulatedTwin` provides the explicit fault model and SLI samples; the verifier itself is purely statistical:

- SLO checks on error rate, p99 latency, and availability
- One-sided bootstrap non-inferiority test on error rate and p99 latency
- Union-intersection combination: both metrics must pass
- Output: a `RecoveryCertificate` with `verified`, pre/post SLO snapshots, effect size, `p_value`, confidence, verification window, violations, and method

A `noop` on a faulty scenario is not certified as recovered.

---

## 5. Safety Boundaries

### Label-leakage boundary

`ObservationStore` in `agents/observations.py` removes ground-truth metadata before any agent sees it:

- `incident_type`
- `severity`
- `expected_condition`
- `incident_id`

Investigation tools take only a target (pod/namespace) and read the active store. Ground truth is retained only for evaluator reporting.

### Policy boundary

`aegis/policy/engine.py` implements a deterministic policy evaluator and mirrors the rules in `aegis/policy/policies/aegis.rego`. `deploy/kind/gatekeeper/` contains a ConstraintTemplate, a Constraint, and a sample rejected remediation. The OPA CLI is used when available.

Policy rules include:

- HIGH-risk actions require approval
- State-changing actions on `payment-prod` at SEV-0/SEV-1 require approval
- Disruptive actions on a healthy baseline require approval
- `kube-system` and `kube-public` are protected
- Change freeze blocks state-changing actions
- `noop` and read-only verbs are always allowed

---

## 6. Provider-Neutral AI Stack

### Chat providers

`aegis/llm/provider.py` exposes `build_chat_model()`:

| Provider | Use |
|---|---|
| `gemini` | Primary cloud provider (Gemini Flash) |
| `groq` | Fast fallback provider |
| `ollama` | Local model (`qwen3:4b` by default) |
| `openai_compatible` | Any OpenAI-compatible-protocol server (vLLM, LM Studio, llama.cpp, etc.) |
| `mock` | Deterministic offline model for tests and CI |

No agent imports a vendor SDK directly. Model IDs are configured through environment variables.

### Embeddings

`aegis/llm/embeddings.py` exposes `build_embeddings()`:

- Default: local `BAAI/bge-small-en-v1.5` via FastEmbed (384 dimensions, offline, no API key)
- Optional: Gemini embeddings
- `mock`: deterministic hash embeddings for tests

Changing embedding provider requires a matching pgvector schema and a re-index.

---

## 7. Telemetry and Evidence Plane

- `aegis/telemetry/prometheus.py` — instant/range Prometheus queries with NaN/Inf filtering
- `aegis/telemetry/loki.py` — count, ratio, and presence log queries
- `aegis/telemetry/k8s_events.py` — Kubernetes event collection and reason aggregation
- `aegis/evidence/collectors.py` — converts telemetry into `EvidenceItem` records with source, signal, value, timestamps, TTL, provenance, and labels; deterministic evidence IDs support replay
- `aegis/evidence/schema.py` — `EvidenceItem`, `EvidenceSet`, `EvidenceQuality`, gates, and serialization
- `aegis/evidence/gate.py` — `EvidenceGate`, `GateOutcome`, and the orchestrator state adapter

---

## 8. Evaluation and Reproducibility

### Offline test suite

```bash
python3 -m pytest -q
```

Current result: **234 passing tests**. Tests force `LLM_PROVIDER=mock`, `EMBEDDING_PROVIDER=mock`, and disable LangSmith tracing through `tests/conftest.py`.

### Evidence-quality baseline

```bash
make evidence-baseline
```

Properties: 5 scenarios × 5 clusters × 3 seeds × 3 conditions = **225 deterministic rows**, zero LLM calls, fixed seeds.

| Condition | n | Overall | Completeness | Freshness | Consistency | Corroboration | Pass | Acquire | Abstain |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Clean | 75 | 0.800 | 1.000 | 1.000 | 1.000 | 0.800 | 80% | 0% | 20% |
| Degraded | 75 | 0.791 | 1.000 | 0.941 | 1.000 | 0.800 | 80% | 0% | 20% |
| Adversarial | 75 | 0.566 | 1.000 | 1.000 | 0.155 | 0.800 | 0% | 80% | 20% |

The no-gate baseline acts on 100% of incidents in every condition. Under adversarial evidence, the gate passes no snapshot and instead acquires or abstains.

### Reproducibility

`REPRODUCIBILITY.md` lists the exact commands and recorded results. `make name-check` verifies repository hygiene.

---

## 9. Repository Map

```
aegis/
├── llm/          provider-neutral chat + embedding factories
├── telemetry/    Prometheus, Loki, Kubernetes event collectors
├── evidence/     OACG quality scoring, evidence schema, gate, acquisition, degradation
├── risk/         action risk scoring, conformal calibration, per-cluster budgets
├── policy/       deterministic policy boundary + Rego mirror
└── twin/         SLOs, bootstrap non-inferiority verifier, recovery certificates

agents/           LangGraph multi-agent pipeline + label-free observation store
evaluation/       deterministic evidence baseline and evaluation pipeline
deploy/kind/      kind cluster config, namespaces, Gatekeeper policy
tests/            234 automated tests
docs/             architecture plan, review content, this explainer
```

---

## 10. Status and Limitations

**Working now**

- Provider-neutral LLM and embedding layer
- Label-free observation store and telemetry/evidence plane
- OACG gate with budgeted acquisition and orchestrator abstain routing
- Conformal risk controller with per-cluster budgets
- Deterministic policy engine with Rego/Gatekeeper mirror
- Digital-twin recovery certification
- 234 passing tests and a 225-row recorded baseline

**In progress / limitations**

- Live kind-cluster and Gatekeeper validation has not been run on this machine; manifests and policy tests are implemented.
- The OPA binary is not installed locally, so the Rego mirror has not been executed against real OPA.
- The digital twin uses an explicit simulated fault model; real shadow traffic is future work.
- Calibration data is limited; per-fault-family calibration is future work.
- Paper-scale experiments, ablations, and the final journal draft remain to be completed.
