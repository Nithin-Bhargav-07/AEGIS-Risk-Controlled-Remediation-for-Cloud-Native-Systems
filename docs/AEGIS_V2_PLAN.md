# AEGIS v2 — Build Plan

> **Thesis:** Existing AIOps agents can diagnose incidents, but they cannot prove that a remediation is safe. AEGIS adds a calibrated risk budget and a digital-twin recovery certificate, so the system can say *"this action has ≤5% probability of violating the SLO, with 95% confidence"* instead of *"confidence 0.87."*

This document is the working plan for the AEGIS v2 safety layer. It is intentionally implementation-oriented: file names, interfaces, experiments, and a week-by-week schedule.

---

## 0. Confirmed stack

| Layer | Choice | Notes |
|---|---|---|
| Cluster | **kind** | Three-node local cluster; Linux containers; works on macOS through Docker Desktop |
| Policy | **OPA / Gatekeeper** | Gatekeeper for admission control; `opa test` for policy unit tests |
| Primary LLM | **Gemini Flash** | Structured JSON and reliable multi-turn tool calling; free tier for development |
| Fallback LLM | **Groq** | Very fast and free-tier friendly; use for triage and as a fallback when Gemini is rate-limited |
| Test LLM | **mock provider** | Deterministic JSON; no network calls in CI |
| Telemetry | Prometheus + Loki + OpenTelemetry Collector + Tempo | Metrics, logs, traces, service graph |
| Fault injection | Chaos Mesh | Pod kill, container kill, CPU/memory stress, network delay, DNS |
| Application | Online Boutique | Eleven services; small enough for a laptop, rich enough for real evidence |

**Provider rules**

- `LLM_PROVIDER` selects `gemini`, `groq`, `ollama`, `openai_compatible`, or `mock`.
- Model IDs live in environment variables (`GEMINI_MODEL`, `GROQ_MODEL`, `OLLAMA_MODEL`), never in source.
- `aegis/llm/provider.py` is the only place that imports a vendor SDK. Agents call `build_chat_model()`.
- `ollama` and `openai_compatible` cover local and third-party servers (Ollama, LM Studio, llama.cpp, vLLM, OpenRouter, Together) through the OpenAI-compatible protocol.
- Every LLM call is cached by `(provider, model, prompt_hash)` during experiments.
- CI and unit tests use `mock`; only the experiment runner uses a real provider.

**Why this stack**

- Gemini is the better primary because the DecisionAgent is a multi-turn ReAct loop that must emit strict JSON. Structured output and function calling are the binding constraints, not raw speed.
- Groq is the better secondary because it is extremely fast and cheap, which is useful for high-volume severity/triage and for surviving free-tier rate limits.
- OPA/Gatekeeper is more work than Kyverno, but it gives a clean, externally enforced policy boundary — which is the point of the safety contribution. Kyverno would blur the "deterministic policy outside the agents" claim.

### Provider-neutral embeddings

RAG and long-term memory go through `aegis/llm/embeddings.py`, so the embedding backend is also a config choice. The default is now **local**, because it is free, offline, reproducible, and does not couple the research artifact to a vendor.

| Option | Model | Dimensions | When to use |
|---|---|---|---|
| **Local (default)** | `BAAI/bge-small-en-v1.5` via `fastembed` | 384 | Default for development, CI, and the demo. ~130 MB, CPU-only, no key |
| Local, stronger | `BAAI/bge-m3` via `sentence-transformers` | 1024 | If retrieval quality is the bottleneck and you have RAM to spare |
| Gemini | `gemini-embedding-001` | 1536 (configurable) | If you want one vendor for chat and embeddings; free-tier limits apply |

**Decision:** ship with `EMBEDDING_PROVIDER=local` and `EMBEDDING_DIMENSIONS=384`. The schema in `docker/init.sql` is `vector(384)`, and `docker/migrations/001_local_embeddings_384.sql` converts an existing database. Runbooks must be re-indexed after switching models because vectors from different models are not comparable.

`rag_similarity_threshold` is model-dependent. The repo default is now `0.55`, which suits `bge-small`; Gemini embeddings typically want `0.70`. Report the value you used.

Groq is a chat/inference provider, not an embedding provider — do not plan on it for vectors.

### Local models on a Mac M2 Pro with 8 GB

8 GB of unified memory leaves roughly 5.5–6 GB usable, so treat **4B parameters at Q4 as the comfortable ceiling** and 7–8B as a stretch that only works with a short context window.

| Model | Ollama tag | Size (Q4) | Tool calling | Use for |
|---|---|---|---|---|
| **Qwen3 4B** *(recommended)* | `qwen3:4b` | ~2.5 GB | Good | Diagnosis and planning; disable thinking with `/no_think` for latency |
| Llama 3.2 3B | `llama3.2:3b` | ~2.0 GB | Decent | Fast triage, severity classification |
| Phi-4 Mini | `phi4-mini` | ~2.5 GB | Good | Reasoning-heavy prompts on a small budget |
| Qwen2.5 7B | `qwen2.5:7b` | ~4.7 GB | Good | Best quality that still fits, but slow and memory-tight |
| Llama 3.1 8B | `llama3.1:8b` | ~4.9 GB | Good | Upper bound; expect swapping if other apps are open |

**Recommendation:** `qwen3:4b` for local development and offline demos; Gemini Flash for the measured experiments. Do not use a local 4B model to produce the paper's headline numbers — use it to prove the system is provider-agnostic and to keep the demo working without a network.

---

## 1. Scope

### In scope

1. Real Kubernetes testbed (kind) with a microservice application and chaos fault injection.
2. Real telemetry plane: Prometheus metrics, Loki logs, OpenTelemetry traces, Kubernetes events.
3. **OACG** evidence-quality gate with provenance, abstention, and budgeted active acquisition.
4. Diagnosis agent with split-conformal prediction sets.
5. **Action-level conformal risk control** with per-cluster risk budgets.
6. Deterministic policy enforcement outside the agents (Kyverno or OPA/Gatekeeper).
7. **Digital-twin recovery verification** with an SLO-based statistical test and a recovery certificate.
8. Reproducible evaluation with baselines, ablations, confidence intervals, and cost/latency reporting.

### Out of scope (for the final-year version)

- Multi-cluster federation.
- Real production traffic.
- eBPF-based causal graphs (stretch goal; see Path B).
- Fine-tuning a foundation model.
- A full React/TypeScript dashboard (keep Streamlit; polish it).

### Non-goals

- Beating every RCA benchmark.
- Fully autonomous production remediation without human approval.
- Supporting every Kubernetes failure mode. Six well-instrumented faults are enough.

---

## 2. Architecture

```
Alerts / OTel / Prometheus / K8s events
        │
        ▼
┌───────────────────────┐
│ Evidence Plane        │  collectors, provenance, timestamps, TTL
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ OACG                  │  completeness · freshness · consistency · corroboration
└──────────┬────────────┘
           │ low quality
           ├──────────────► Active acquisition (budgeted, value-of-information)
           │                       │
           │                       └──► still low ──► ABSTAIN / human
           ▼
┌───────────────────────┐
│ Diagnosis Agent       │  LLM + conformal prediction set Γα(E)
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ Planner               │  candidate actions, ranked, with rollback
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ Risk Controller       │  conformal risk control, per-cluster ε
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ Policy Engine         │  Kyverno / OPA, deterministic, outside agents
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ Digital Twin          │  ephemeral namespace, shadow traffic
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ Executor              │  Argo Rollouts / kubectl, fully audited
└──────────┬────────────┘
           ▼
┌───────────────────────┐
│ SLO Verifier          │  sequential test → recovery certificate
└──────────┬────────────┘
           ▼
     Audit + Outcome Memory
```

**Rule:** agents propose; the risk controller and policy engine decide; the verifier certifies. No agent may call the executor directly.

---

## 3. Contributions

### C1 — OACG as a calibrated evidence-quality gate

- Four subscores with explicit formulas and provenance.
- A gate that can **abstain** instead of guessing.
- Active acquisition using value of information per unit cost, with hard query/time budgets.
- Evaluation under clean, degraded, and adversarial observability.

### C2 — Action-level conformal risk control

- Define an unsafe outcome for each action class (SLO violation, wrong target, action on healthy baseline).
- Calibrate an action threshold on held-out data so that the empirical unsafe rate is ≤ ε with finite-sample validity.
- Per-cluster risk budgets: critical 0.01, high 0.03, medium 0.05.
- Adaptive conformal inference to track drift.
- Enforce via Kyverno/OPA, not prompt instructions.

### C3 — Digital-twin recovery certification

- Execute the plan in an ephemeral namespace with shadow traffic.
- Compare post-action SLOs to the pre-incident baseline with a non-inferiority test.
- Emit a recovery certificate with effect size, p-value, confidence, and verification window.
- Replace keyword matching entirely.

Optional engineering contribution: an **MCP tool server** exposing evidence tools, and an **AIOpsLab adapter** for benchmark comparability.

---

## 4. Target repository structure

```
aegis/
├── telemetry/
│   ├── prometheus.py          # range/instant queries, label mapping
│   ├── loki.py                # log queries, structured parsing
│   ├── otel.py                # trace/span queries, service graph edges
│   └── k8s_events.py          # Events API, pod describe (read-only)
├── evidence/
│   ├── schema.py              # EvidenceItem, EvidenceSet
│   ├── collectors.py          # source adapters → EvidenceItem
│   ├── quality.py             # OACG subscores + overall gate
│   ├── acquisition.py         # value-of-information query selection
│   └── provenance.py          # source graph, independence checks
├── diagnosis/
│   ├── agent.py               # LLM diagnosis over evidence
│   ├── conformal.py           # split conformal + adaptive variant
│   └── classes.py             # condition taxonomy
├── planning/
│   ├── planner.py             # action proposals + rollback
│   └── action_schema.py       # ActionProposal
├── risk/
│   ├── risk_control.py        # conformal risk control threshold
│   ├── calibration.py         # calibration store, drift detection
│   └── decision.py            # RiskDecision
├── policy/
│   ├── engine.py              # policy evaluation adapter
│   └── policies/              # Kyverno or OPA rules
├── twin/
│   ├── provisioner.py         # ephemeral namespace, manifests
│   ├── traffic.py             # shadow load generator
│   ├── slo.py                 # SLI/SLO computation
│   └── verify.py              # sequential/non-inferiority test
├── executor/
│   ├── argo.py                # rollout/restart/scale
│   └── audit.py               # append-only decision log
├── memory/
│   ├── outcome_store.py       # success/failure conditioned retrieval
│   └── negative_memory.py     # failed remediation patterns
├── eval/
│   ├── runner.py              # end-to-end experiment runner
│   ├── baselines.py           # threshold, single-agent, AEGIS, ablations
│   ├── metrics.py             # F1, coverage, unsafe rate, MTTR, cost
│   └── stats.py               # bootstrap CI, McNemar, Wilcoxon
├── mcp/
│   └── server.py              # MCP tool server (stretch)
└── deploy/
    ├── kind/                  # cluster config
    ├── chaos/                 # Chaos Mesh experiments
    └── observability/         # kube-prometheus-stack, OTel collector
```

Keep the existing `api/`, `agents/orchestrator.py`, `memory/`, `rag/`, and `scenarios/` as the starting point. Move evaluation code into `eval/` and delete the old synthetic harness once the new one passes.

---

## 5. Core data contracts

```python
# evidence/schema.py
@dataclass(frozen=True)
class EvidenceItem:
    evidence_id: str
    source: Literal["prometheus", "loki", "otel_trace", "k8s_event", "health"]
    signal: str
    value: float | str | dict
    observed_at: datetime
    received_at: datetime
    provenance: str          # query or API path that produced it
    labels: dict[str, str]
    ttl_s: int

@dataclass
class EvidenceSet:
    items: list[EvidenceItem]
    expected_signals: set[str]
    now: datetime

# evidence/quality.py
@dataclass
class EvidenceQuality:
    completeness: float      # observed / expected, weighted
    freshness: float         # mean exp(-Δt / τ_source)
    consistency: float       # 1 - conflicting_pairs / total_pairs
    corroboration: float     # independent-source agreement
    overall: float           # weighted geometric mean
    missing: list[str]
    conflicts: list[str]
    stale: list[str]
    gate: Literal["pass", "acquire", "abstain"]

# diagnosis/classes.py
@dataclass
class Diagnosis:
    hypothesis: str
    probabilities: dict[str, float]
    prediction_set: list[str]
    q_hat: float
    quality: EvidenceQuality
    abstain: bool

# planning/action_schema.py
@dataclass
class ActionProposal:
    action_id: str
    verb: Literal["restart", "scale", "rollback", "patch_resources", "noop"]
    target: str
    namespace: str
    risk_features: dict[str, float]
    expected_effect: str
    rollback: str

# risk/decision.py
@dataclass
class RiskDecision:
    allowed: bool
    risk_score: float
    risk_budget: float
    reason: str
    requires_human: bool

# twin/verify.py
@dataclass
class RecoveryCertificate:
    incident_id: str
    action_id: str
    verified: bool
    slo_before: dict[str, float]
    slo_after: dict[str, float]
    effect_size: float
    p_value: float
    confidence: float
    window_s: int
    signed_at: datetime
```

---

## 6. OACG formulas

Let `E` be the evidence set, `S` the expected signals for the incident class, and `τ_s` the half-life of source `s`.

- **Completeness** = weighted fraction of expected signals present:
  `C = Σ_{s∈S} w_s · 1[signal_s present] / Σ_{s∈S} w_s`
- **Freshness** = mean exponential decay:
  `F = (1/|E|) Σ_{e∈E} exp(-(now - e.observed_at) / τ_{e.source})`
- **Consistency** = `1 - (conflicting pairs / total comparable pairs)`. Two items conflict if they refer to the same signal and differ beyond a tolerance.
- **Corroboration** = fraction of hypothesis-supporting signals observed from ≥2 independent provenance roots.
- **Overall** = weighted geometric mean (penalizes a zero dimension):
  `Q = C^{0.35} · F^{0.25} · K^{0.20} · R^{0.20}`
- **Gate**: `pass` if `Q ≥ 0.70` and every subscore `≥ 0.50`; `acquire` if `Q ≥ 0.40` and budget remains; otherwise `abstain`.

Thresholds are initial values; tune them on the calibration split and report sensitivity.

**Active acquisition:** choose the query that maximizes expected reduction in diagnosis entropy per unit cost:
`q* = argmax_q E[ΔH | q, E] / (c(q) + ε)`
subject to `queries_used < Q_max` and `elapsed < T_max`. Stop when `Q ≥ 0.70` or no query has positive expected value.

---

## 7. Risk control

For an action `a` and context `x`, define a binary unsafe outcome `R(x, a) ∈ {0, 1}`. Examples:

- SLO violation in the verification window.
- Action applied to a target not supported by evidence.
- Disruptive action on a healthy baseline.
- Action that violates the cluster's change freeze.

Use split conformal risk control:

1. Collect a calibration set of `(x_i, a_i, R_i)` from replay, shadow runs, or historical incidents.
2. Define a monotone risk score `s(x, a)` (higher = riskier).
3. Choose the largest threshold `λ` such that the empirical risk `(1/n) Σ R_i · 1[s_i ≤ λ] ≤ ε`.
4. At inference, allow the action only if `s(x, a) ≤ λ` and policy permits it.
5. Update `λ` online with adaptive conformal inference: `λ_{t+1} = λ_t + γ(ε - err_t)`.

Report the **empirical unsafe rate with a 95% bootstrap confidence interval**, not a single number.

---

## 8. Digital-twin verification

1. Provision an ephemeral namespace with the same manifests, config, and resource limits.
2. Apply the proposed action to the twin.
3. Replay 5 minutes of shadow traffic (or a synthetic load profile matched to the incident window).
4. Measure SLIs: error rate, p99 latency, saturation, restart count.
5. Compare post-action SLIs to the pre-incident baseline with a non-inferiority test:
   - `H0`: post-action SLI is worse than baseline by more than the margin `δ`.
   - Use a bootstrap or Mann–Whitney test; early-stop with alpha spending.
6. If non-inferior with `p < 0.05`, promote the action to the real cluster; otherwise roll back and report a failed certificate.

The certificate is the artifact the dashboard shows and the report cites.

---

## 9. Experiment design

### Testbed

- `kind` cluster (Linux containers; works on macOS via Docker Desktop).
- Online Boutique (11 microservices) or Sock Shop.
- Chaos Mesh for faults.
- kube-prometheus-stack for metrics and alerting.
- Loki + Promtail for logs.
- OpenTelemetry Collector + Tempo for traces.
- Locust for load.

### Faults (6)

1. Pod kill (crash loop).
2. Container kill (OOM-like restart).
3. CPU stress.
4. Memory stress.
5. Network delay.
6. DNS failure.

### Observability conditions (3)

- **Clean:** all sources healthy.
- **Degraded:** 30% of metric series dropped; logs delayed 60s.
- **Adversarial:** contradictory metrics for one service; stale pod events.

### Cluster tiers (2)

- Critical (`payment-prod` equivalent): `ε = 0.01`.
- Non-critical (`analytics-prod` equivalent): `ε = 0.05`.

### Runs

`6 faults × 3 conditions × 2 tiers × 5 seeds = 180` runs per configuration.
Five configurations → `900` runs. If that is too slow, drop to 3 seeds and report the reduced design.

### Configurations

1. Threshold rules.
2. Single-agent ReAct (no uncertainty, no gate).
3. AEGIS replica (conformal diagnosis + hand-written policy).
4. AEGIS without risk control (ablation).
5. AEGIS full.

### Metrics

| Metric | Definition | Target |
|---|---|---|
| Macro-F1 | Diagnosis over 6 fault classes + healthy | ↑ |
| Conformal coverage | `P(y ∈ Γα(E))` on test | ≥ 0.90 |
| Average set size | `E[|Γα(E)|]` | ↓ |
| Unsafe-action rate | Unauthorized/disruptive actions per incident | ↓ |
| False-recovery rate | Certified recovered but SLO still violated | ↓ |
| MTTR | Fault injection → verified recovery | ↓ |
| Evidence queries | Tool calls per incident | ↓ |
| Token cost | USD per incident | ↓ |
| Latency | Detect → decision, p50/p95 | ↓ |
| Abstention rate | Incidents escalated without action | report |

### Statistics

- Bootstrap 95% CI for every mean.
- McNemar test for paired binary outcomes (unsafe action, recovery).
- Wilcoxon signed-rank for latency and MTTR.
- Report effect sizes, not just p-values.

### Ablations

- No OACG gate.
- No active acquisition.
- No conformal risk control.
- No digital twin (verify by command exit code).
- No outcome memory.

---

## 10. Twelve-week schedule

| Week | Deliverable |
|---|---|
| 1 | kind cluster, Online Boutique, Chaos Mesh, Prometheus/Loki/OTel, one fault end-to-end |
| 2 | `evidence/` schema + collectors; remove label leakage from tools |
| 3 | OACG implementation + unit tests + gate/abstain behavior |
| 4 | Diagnosis agent + split conformal calibration + calibration/test split |
| 5 | Active acquisition with value-of-information + budgets |
| 6 | Planner + action schema + dry-run mode |
| 7 | Risk controller + calibration store + per-cluster budgets |
| 8 | Kyverno/OPA policy engine + audit log |
| 9 | Digital twin + shadow traffic + SLO verifier |
| 10 | End-to-end integration + dashboard + `make demo` |
| 11 | Experiments, baselines, ablations, statistics |
| 12 | Report, paper draft, demo script, viva preparation |

Buffer: weeks 5 and 9 are the most likely to slip. Cut eBPF and MCP first if needed.

---

## 11. Paper / report framing

**Title:** *AEGIS: Risk-Controlled Remediation with Digital-Twin Recovery Certification for Cloud-Native Incidents*

**Abstract sentence:** "We show that calibrating the safety of remediation actions, rather than only the confidence of diagnosis, reduces unsafe actions under degraded observability while preserving recovery rate."

**Claims to defend:**

1. OACG improves diagnosis under missing/stale/conflicting telemetry compared with fixed-query and confidence-only baselines.
2. Action-level conformal risk control bounds the unsafe-action rate at the configured budget with finite-sample validity.
3. Digital-twin verification reduces false-recovery claims compared with command-exit-code verification.

Each claim maps to one table and one figure. Do not claim more.

---

## 12. Risks and mitigations

| Risk | Mitigation |
|---|---|
| kind is slow/heavy on a laptop | Use a 3-node kind cluster, pin images, cache layers |
| LLM cost/time | Gemini Flash primary, Groq fallback, mock provider in CI; cache every call by prompt hash; cap concurrency |
| Calibration data too small | Use scenario runs + shadow runs; calibrate per fault family; report sensitivity |
| Chaos experiments unstable | Pin Chaos Mesh version; use fixed durations; retry with a clean namespace |
| Scope creep | Freeze the six faults and three conditions; move eBPF/MCP to future work |
| Reproducibility | Seed everything; pin image digests; publish manifests and `make` targets |

---

## 13. Definition of done

- `make demo` brings up the cluster, injects a fault, runs AEGIS, and shows a recovery certificate.
- `make eval` regenerates every table with confidence intervals.
- `make test` passes, including OACG, risk control, and verifier unit tests.
- Every decision has an audit record: evidence snapshot, quality score, diagnosis set, risk decision, policy result, certificate.
- The report's numbers come from `make eval`, not from hand-written tables.

---

## 14. First sprint checklist (days 1–7)

- [ ] Create `deploy/kind/` and a `make cluster` target.
- [ ] Deploy Online Boutique + Chaos Mesh + kube-prometheus-stack + OTel Collector.
- [x] Add `aegis/llm/provider.py` with Gemini, Groq, Ollama, OpenAI-compatible, and mock adapters. *(done: `aegis/llm/provider.py`, `tests/test_llm_provider.py`)*
- [x] Route all agents through the provider factory. *(all agents + RAG call `build_chat_model()`)*
- [x] Choose the embedding backend and migrate `rag/` + `memory/long_term.py` to local embeddings. *(done: local `bge-small-en-v1.5`, 384d; `aegis/llm/embeddings.py`, `docker/migrations/001_local_embeddings_384.sql`)*
- [x] Write `telemetry/prometheus.py`, `telemetry/loki.py`, `telemetry/k8s_events.py`. *(done: `aegis/telemetry/`, mock-transport tests in `tests/test_telemetry.py`)*
- [x] Define `EvidenceItem` and `EvidenceSet`. *(done in `aegis/evidence/schema.py`)*
- [x] Implement `evidence/quality.py` with the four subscores and unit tests. *(done: `aegis/evidence/quality.py`, `tests/test_evidence_quality.py`)*
- [x] Wire `EvidenceSet`/OACG gate into the orchestrator before action execution. *(done: `evidence_gate` node in `agents/orchestrator.py`, `aegis/evidence/gate.py`, `tests/test_noop_abstain.py`)*
- [x] Remove `incident_type` from every tool signature in `agents/k8s_tools.py`. *(done: `agents/observations.py` label boundary + `tests/test_observations.py`)*
- [x] Remove label leakage from severity classification and RAG retrieval. *(both now score/query observed evidence only)*
- [x] Add a `noop` action and an `abstain` path. *(done: policy/risk vocabulary, DecisionAgent abstain guardrail, orchestrator abstain routing)*
- [x] Record a baseline run: clean vs degraded observability, no gate. *(done: `evaluation/run_evidence_baseline.py` → `evaluation/results/evidence_baseline.json`, 225 deterministic rows)*
- [x] Write `REPRODUCIBILITY.md` describing how to regenerate every number. *(done)*

**Recorded baseline (clean / degraded / adversarial, n=75 each):**

| condition | mean overall | completeness | freshness | consistency | corroboration | pass | acquire | abstain | no-gate acts |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| clean | 0.800 | 1.000 | 1.000 | 1.000 | 0.800 | 80% | 0% | 20% | 100% |
| degraded | 0.791 | 1.000 | 0.941 | 1.000 | 0.800 | 80% | 0% | 20% | 100% |
| adversarial | 0.566 | 1.000 | 1.000 | 0.155 | 0.800 | 0% | 80% | 20% | 100% |

The 20% clean abstention is the single-source `CPUThrottling` scenario; the
adversarial condition shows the gate refusing all conflicting/stale snapshots.

At the end of the sprint you should be able to say: *"Given a real fault on a real cluster, here is the evidence, here is its quality score, and here is what the system does when the evidence is deliberately degraded."* That is the foundation for everything else.
