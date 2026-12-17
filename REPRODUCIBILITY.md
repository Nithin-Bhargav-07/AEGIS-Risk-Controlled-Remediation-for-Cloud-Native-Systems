# Reproducibility Guide

This file describes how every reported number in the AEGIS repository is
regenerated. All unit tests and baselines run offline; no LLM key, database, or
cluster is required.

## Environment

```bash
pip install -e ".[dev]"
```

`tests/conftest.py` forces `LLM_PROVIDER=mock` and `EMBEDDING_PROVIDER=mock` so
the test suite and offline baselines never call a paid API.

## Fast checks

```bash
# Full unit test suite (234 tests)
python3 -m pytest -q

# Provider / embedding selection
make provider
```

## Evidence-quality baseline (clean vs degraded vs adversarial)

```bash
make evidence-baseline
# equivalent:
LLM_PROVIDER=mock EMBEDDING_PROVIDER=mock python3 -m evaluation.run_evidence_baseline
```

Properties:

- **Deterministic:** fixed seeds `[11, 23, 37]`, fixed scenario list
  (`HealthyBaseline`, `CrashLoopBackOff`, `APILatencySpike`, `CPUThrottling`,
  `OOMKilled`), fixed clusters (5), fixed conditions (`clean`, `degraded`,
  `adversarial`).
- **No LLM / network:** 5 × 5 × 3 × 3 = 225 rows, zero LLM calls.
- **Output:** `evaluation/results/evidence_baseline.json` (summary + per-row
  quality subscores, gate decisions, and no-gate vs gated action rates).

Recorded run (v0.2.0, `DEFAULT_TRIAGE_SIGNALS = {"service_degraded"}`):

| condition | n | mean overall | completeness | freshness | consistency | corroboration | pass | acquire | abstain |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| clean | 75 | 0.800 | 1.000 | 1.000 | 1.000 | 0.800 | 80% | 0% | 20% |
| degraded | 75 | 0.791 | 1.000 | 0.941 | 1.000 | 0.800 | 80% | 0% | 20% |
| adversarial | 75 | 0.566 | 1.000 | 1.000 | 0.155 | 0.800 | 0% | 80% | 20% |

No-gate baseline acts on 100% of incidents in every condition. The 20% abstention
in clean runs is `CPUThrottling`, which emits application logs only (one source,
so corroboration is 0 and the gate correctly refuses to proceed). Degraded
drops 30% of Prometheus series and delays log observations by 60 s (freshness
0.941, still above the pass threshold). Adversarial adds a contradictory
Prometheus observation for every series and makes Kubernetes events stale;
consistency collapses to 0.155 and no snapshot passes.

## Other evaluation assets

- `evaluation/run_evaluation.py` — AI-Judge evaluation against
  `evaluation/datasets/gold_truth.json` (requires PostgreSQL and a live LLM
  provider; not part of the offline baseline).
- `evaluation/pipeline/runner.py` — evaluated pipeline for conformal diagnosis
  and remediation authorization (`FullAEGIS` and baselines).
- `evaluation/results/evidence_baseline.json` — the v2 evidence-quality baseline
  recorded by `make evidence-baseline`; this is the authoritative result file.

## Safety-layer verification commands

```bash
python3 -m pytest tests/test_evidence_quality.py tests/test_telemetry.py \
  tests/test_evidence_plane.py tests/test_risk_control.py \
  tests/test_policy_engine.py tests/test_digital_twin.py \
  tests/test_noop_abstain.py tests/test_observations.py -q
```

## Old-name hygiene check

```bash
make name-check
# must exit 0 with no output
```
