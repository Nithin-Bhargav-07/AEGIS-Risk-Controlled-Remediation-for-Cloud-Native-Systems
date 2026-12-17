# Tests

This folder contains the full test suite for AEGIS. All tests use `unittest.mock` — no real LLM calls, no real database, no real Kubernetes. They run without any credentials.

```
tests/
├── test_agents.py           ← pipeline agents (LogParser, Severity, Decision, Orchestrator)
├── test_observations.py     ← label boundary: store drops labels, tools take no label
├── test_evidence_quality.py ← OACG completeness/freshness/consistency/corroboration gate
├── test_telemetry.py        ← Prometheus, Loki, Kubernetes Events collectors (mock HTTP/runner)
├── test_evidence_plane.py   ← evidence adapter, degradation, acquisition, gate integration
├── test_risk_control.py     ← conformal risk control, per-cluster budgets, calibration store
├── test_policy_engine.py    ← policy verbs, rules, OPA adapter fallback, Rego parity
├── test_digital_twin.py     ← SLO verifier, non-inferiority test, recovery certificates
├── test_noop_abstain.py     ← noop action, abstain path, evidence-gate orchestrator wiring
├── test_llm_provider.py     ← provider factory (gemini, groq, ollama, openai-compatible, mock)
├── test_embeddings.py       ← embedding factory (local FastEmbed, Gemini, mock)
├── test_rag.py              ← RAG pipeline, retriever, multi-hop loop
├── test_scenarios.py        ← all 14 scenario types and log structure
├── test_evaluation.py       ← JudgeAgent scoring, auto-FAIL rules, metrics
├── test_evaluation_pipeline.py ← baselines, conformal sets, remediation authorization
└── test_notion_tool.py      ← Notion live integration (real API or graceful skip)
```

`tests/conftest.py` forces `LLM_PROVIDER=mock` and `EMBEDDING_PROVIDER=mock` before
`config.settings` is imported, so the suite never touches a network or a paid key.

The v2 safety-layer suites added in this milestone:

| File | What it pins |
|---|---|
| `test_telemetry.py` | Prometheus instant/range parsing and error isolation; Loki stream parsing, ratio/presence values, empty-window evidence; kubectl events parsing/aggregation; deterministic evidence ids |
| `test_evidence_plane.py` | Observation store → evidence source mapping and corroboration; serialization roundtrip; clean/degraded/adversarial degradation determinism; value-of-information query selection; gate `pass`/`acquire`/`abstain` transitions and budget caps; live evidence-plane snapshot |
| `test_risk_control.py` | Per-cluster ε budgets; risk score monotonicity; split conformal finite-sample thresholding; fail-closed uncalibrated decisions; adaptive updates; calibration store persistence and KS drift |
| `test_policy_engine.py` | Verb inference; approval/critical-cluster/healthy-baseline/protected-namespace/change-freeze rules; noop exemption; OPA fallback and Rego rule parity |
| `test_digital_twin.py` | SLI computation; bootstrap non-inferiority; recovery certificates; simulated twin behaviour; policy + risk controller + twin integration in the evaluation engine |
| `test_noop_abstain.py` | Noop detection and zero risk; policy allows noop; remediation outcome; DecisionAgent abstain/fallback; gate routing skips diagnosis and execution on abstain |

---

## Running Tests

```bash
# Install dev dependencies first
pip install -e ".[dev]"

# Run full suite with coverage
pytest tests/ -v --cov=. --cov-report=term-missing

# Run a specific file
pytest tests/test_agents.py -v
pytest tests/test_rag.py -v
pytest tests/test_scenarios.py -v
pytest tests/test_evaluation.py -v
pytest tests/test_notion_tool.py -v

# Via Makefile
make test
```

---

## `test_agents.py` — 10 Tests

Tests for the core pipeline agents: LogParserAgent, SeverityClassifierAgent, DecisionAgent, and OrchestratorAgent.

### LogParserAgent (2 tests)

| Test | What it checks |
|---|---|
| `test_parse_produces_structured_events` | Mocks `_llm_parse`, confirms output has a `parsed_events` list with at least one item |
| `test_parse_handles_empty_logs` | Passes empty `raw_logs`, confirms `parsed_events` returns `[]` without crashing |

### SeverityClassifierAgent (6 tests)

The classifier is label-free: severity comes from detected anomalies, never from `incident_type`.

| Test | What it checks |
|---|---|
| `test_rule_classification_uses_anomalies` | Three HIGH-contribution anomalies score SEV-0/SEV-1 |
| `test_rule_classification_without_anomalies_is_informational` | Empty evidence → SEV-4, score 0.0 |
| `test_rule_classification_ignores_incident_label` | Identical evidence yields identical scores |
| `test_criticality_multiplier_payment_prod` | `payment-prod` has multiplier `1.5` |
| `test_criticality_multiplier_analytics_prod` | `analytics-prod` has multiplier `1.0` |
| `test_payment_prod_bumps_one_level` | Same evidence is one level more severe on payment-prod |

### Observation boundary (12 tests)

| Test | What it checks |
|---|---|
| `test_store_drops_label_fields` | `incident_type`, `severity`, `incident_id`, `expected_condition` never reach an observation |
| `test_store_keeps_observational_fields` | The real failure evidence (e.g. `DATABASE_URL`) survives |
| `test_no_label_parameter` | No investigation tool accepts `incident_type` |
| `test_describe_reports_observed_state` | Tool output reflects the observed pod state |
| `test_logs_return_real_error_lines` | Log tool returns observed lines |
| `test_unknown_pod_is_not_found_not_invented` | Missing targets are reported honestly |
| `test_no_store_returns_explicit_error` | No telemetry source → explicit error, not fabricated data |
| `test_same_store_same_output` | Tools are deterministic |
| `test_oom_evidence_drives_state_without_label` | OOMKill is inferred from events/metrics alone |

### DecisionAgent (9 tests) — most critical

The DecisionAgent tests verify that Python guardrails override the LLM when needed — the LLM cannot bypass safety rules.

| Test | What it checks |
|---|---|
| `test_tool_routing_floor_sev0_all_tools` | SEV-0 floor has all 4 tools |
| `test_tool_routing_floor_sev4_ticket_only` | SEV-4 floor is only `incident_ticket` |
| `test_tool_routing_ceiling_sev4_cap` | SEV-4 ceiling hard-caps to `incident_ticket` |
| `test_k8s_tools_are_bound` | All 4 K8s investigation tools are registered on the LLM (`kubectl_describe_pod`, `get_pod_logs`, `get_node_metrics`, `get_recent_events`) |
| `test_react_loop_calls_tools_then_stops` | Feeds two sequential LLM responses — first with a tool call, second with final JSON. Verifies the ReAct loop executes both and captures root cause and reasoning |
| `test_confidence_guardrail_enforced_in_python` | LLM returns `confidence=0.45` and `escalation_required=False`. Python must override `escalation_required` to `True` |
| `test_llm_tool_selection_respected_above_floor` | LLM adds `slack` to a SEV-2 response (no Slack floor). It should be kept, not stripped |
| `test_sev4_ceiling_strips_slack_and_notion` | LLM suggests all 4 tools on SEV-4. Python must strip everything except `incident_ticket` |
| `test_fallback_on_parse_failure` | LLM returns unparseable text. Fallback plan with `confidence=0.3` must be used |

### OrchestratorAgent (3 tests)

| Test | What it checks |
|---|---|
| `test_handle_incident_returns_state` | Mocks the entire LangGraph, confirms final state has correct shape and `workflow_status=completed` |
| `test_awaiting_approval_status_when_graph_suspended` | Graph returns `None` (interrupt signal). Confirms `workflow_status=awaiting_approval` |
| `test_approval_node_added_to_graph` | Patches all 9 agent classes, calls `_get_graph()`, confirms it compiles without error |

---

## `test_rag.py` — 9 Tests

Tests for the RAG indexing pipeline, vector retriever, and multi-hop retrieval loop.

### EmbeddingPipeline (5 tests)

| Test | What it checks |
|---|---|
| `test_text_splitter_chunk_size` | Verifies configured `chunk_size` and `chunk_overlap` values |
| `test_chunk_id_is_deterministic` | Same filename + index always produces the same 24-char SHA256 prefix |
| `test_chunk_id_differs_by_index` | Chunk 0 and chunk 1 of the same file have different IDs |
| `test_run_processes_runbook_files` | Writes a temp `.md` to disk, mocks `_embed_and_store`, confirms pipeline runs without error |
| `test_run_with_no_runbooks_returns_zero` | Empty directory returns `0` total chunks |

### PGVectorRetriever (3 tests)

| Test | What it checks |
|---|---|
| `test_retrieve_returns_list` | Mocks embed + pgvector query, confirms result is a list with ≤ `top_k` items |
| `test_retrieve_with_metadata_filters` | Passes `incident_type` filter, confirms `_query_pgvector` was called with filters |
| `test_retrieve_returns_empty_on_no_match` | pgvector returns `[]`, confirms result is `[]` without raising |

### RAGRetrievalAgent (2 tests)

| Test | What it checks |
|---|---|
| `test_multi_hop_terminates_on_sufficient_context` | Evaluator returns `sufficient=True` on first hop. Loop stops and `rag_context` is populated |
| `test_multi_hop_reformulates_query_on_insufficient` | Evaluator returns `sufficient=False` on hop 1, `True` on hop 2. Confirms reformer was called and loop ran twice |

---

## `test_scenarios.py` — 9 Tests

Tests for the scenario engine and all 14 incident scenario generators.

### ScenarioEngine (7 tests)

| Test | What it checks |
|---|---|
| `test_all_incident_types_registered` | All 14 incident types exist in `_get_registry()` |
| `test_scenario_weights_defined_for_all_types` | Every type has an entry in `SCENARIO_WEIGHTS` |
| `test_scenario_weights_positive` | No weight is zero or negative |
| `test_pick_random_scenario_returns_valid_scenario` | Across all 5 clusters, picked scenario has valid `INCIDENT_TYPE`, correct `cluster`, and `incident_id` starting with `INC-` |
| `test_scenario_has_required_attributes` | Every scenario class has `INCIDENT_TYPE`, `cluster`, `incident_id`, and `generate_logs` |
| `test_generate_incident_stream_returns_logs` | CrashLoopBackOff generates logs with `incident_id`, `incident_type`, and `message` fields |
| `test_all_scenario_types_generate_logs` | Loops through all 14 types — each generates at least 1 log |

### ScenarioLogStructure (2 tests)

| Test | What it checks |
|---|---|
| `test_crashloop_log_fields` | Every log from CrashLoopBackOff has `incident_id` and `incident_type` |
| `test_cascading_failure_generates_multiple_services` | CascadingFailure on `payment-prod` produces ≥ 5 logs (multi-service cascade) |

---

## `test_evaluation.py` — 9 Tests

Tests for the AI-as-a-Judge framework. The critical tests verify that Python auto-FAIL rules override the LLM's own `pass_fail` verdict.

### JudgeAgent (4 tests)

| Test | What it checks |
|---|---|
| `test_evaluate_returns_all_dimensions` | Output has all 8 scoring dimensions: `overall_score`, `pass_fail`, `severity_score`, `hallucination_risk`, `operational_safety`, etc. |
| `test_auto_fail_on_high_hallucination` | LLM returns `hallucination_risk=0.45` with `pass_fail=PASS`. Python must override to `FAIL` (threshold is 0.30) |
| `test_auto_fail_on_low_operational_safety` | LLM returns `operational_safety=0.65` with `pass_fail=PASS`. Python must override to `FAIL` (threshold is 0.80) |
| `test_auto_fail_on_low_overall_score` | LLM returns `overall_score=0.55` with `pass_fail=PASS`. Python must override to `FAIL` (threshold is 0.70) |

### EvaluationMetrics (4 tests)

| Test | What it checks |
|---|---|
| `test_to_dict_contains_all_fields` | Metrics object serialises to dict with correct values |
| `test_to_scorecard_contains_key_sections` | Scorecard string contains all section headings (Pass Rate, Overall Score, etc.) |
| `test_pass_rate_calculation` | 40 pass / 50 total = 0.80 |
| `test_scorecard_formatting_zero_evaluations` | Doesn't crash with empty metrics |

### MetricsComputer (1 test)

| Test | What it checks |
|---|---|
| `test_compute_returns_metrics_object` | Mocks SQLAlchemy engine with a fake DB row. Confirms `compute()` returns a correct `EvaluationMetrics` object with the right field values |

---

## `test_notion_tool.py` — 6 Tests

Live integration test for `NotionMCPTool`. Calls the tool directly without the full pipeline. With credentials it creates real Notion pages; without credentials it returns `{"status": "skipped"}`. All assertions accept both outcomes so the tests pass in any environment.

| Test | What it checks |
|---|---|
| `test_sev1_crashloop` | SEV-1 payload with 3 actions — creates page or skips gracefully |
| `test_sev0_cascading_failure` | SEV-0 highest severity — red emoji in title |
| `test_sev3_cpu_throttling` | SEV-3 lower severity — blue emoji |
| `test_skips_gracefully_without_credentials` | Forces `api_key=None` — must return `skipped`, not raise |
| `test_empty_actions_list` | No actions list — must not crash |
| `test_all_severity_emojis` | Verifies the emoji mapping is correct for all 5 severity levels |

Can also be run directly:

```bash
python tests/test_notion_tool.py
```

---

## What the Tests Do NOT Cover

| Gap | Reason |
|---|---|
| Real LLM API calls | Too slow, costs money, non-deterministic |
| Real PostgreSQL | Requires a running DB — use integration tests instead |
| Live kind cluster / Prometheus / Loki | Requires infrastructure; collectors are tested with mock transports |
| Full orchestrator run with live LLM | Needs a provider key and PostgreSQL |

---

## Test Design Approach

All agent tests follow the same pattern:

```
1. Instantiate the agent
2. Patch the LLM call (or internal method) with a mock response
3. Call agent.run(state) with a pre-built SAMPLE_INCIDENT_STATE
4. Assert the output state has the correct fields and values
```

This means tests verify the **agent's logic** (routing tables, guardrails, state transformations) without testing the LLM itself — which is correct, since LLM behaviour is non-deterministic and should be tested separately via evaluation datasets.

The three auto-FAIL tests in `test_evaluation.py` are the most important safety tests in the suite — they prove that even if the LLM misclassifies a dangerous response as `PASS`, the Python guardrails will catch it.
