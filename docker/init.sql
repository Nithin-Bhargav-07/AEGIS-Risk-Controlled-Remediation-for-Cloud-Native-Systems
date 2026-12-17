-- =============================================================================
-- AEGIS — PostgreSQL + pgvector Schema Initialization
-- Run automatically on first container start via docker-entrypoint-initdb.d
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- -----------------------------------------------------------------------------
-- RAG: Runbook Embeddings Store
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runbook_chunks (
    id              TEXT PRIMARY KEY,
    runbook_id      TEXT NOT NULL,
    runbook_title   TEXT NOT NULL,
    chunk_index     INTEGER NOT NULL,
    content         TEXT NOT NULL,
    -- 384 = BAAI/bge-small-en-v1.5 (local FastEmbed). Change to 1536 for Gemini/OpenAI.
    embedding       vector(384),
    metadata        JSONB DEFAULT '{}',
    incident_type   TEXT,
    severity_level  TEXT,
    cluster_scope   TEXT,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_runbook_chunks_embedding
    ON runbook_chunks USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 100);

CREATE INDEX IF NOT EXISTS idx_runbook_chunks_incident_type
    ON runbook_chunks (incident_type);

CREATE INDEX IF NOT EXISTS idx_runbook_chunks_severity
    ON runbook_chunks (severity_level);

-- -----------------------------------------------------------------------------
-- Incidents: Core Incident Records
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS incidents (
    id                  UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    incident_id         TEXT UNIQUE NOT NULL,
    cluster_name        TEXT NOT NULL,
    namespace           TEXT,
    workload            TEXT,
    incident_type       TEXT NOT NULL,
    severity            TEXT NOT NULL,
    severity_score      FLOAT,
    confidence          FLOAT,
    status              TEXT DEFAULT 'open',
    raw_logs            JSONB DEFAULT '[]',
    parsed_events       JSONB DEFAULT '[]',
    anomalies_detected  JSONB DEFAULT '[]',
    root_cause          TEXT,
    remediation_taken   JSONB DEFAULT '[]',
    tools_executed      JSONB DEFAULT '[]',
    agent_reasoning     TEXT,
    resolution_summary  TEXT,
    created_at          TIMESTAMPTZ DEFAULT NOW(),
    updated_at          TIMESTAMPTZ DEFAULT NOW(),
    resolved_at         TIMESTAMPTZ,
    metadata            JSONB DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_incidents_cluster ON incidents (cluster_name);
CREATE INDEX IF NOT EXISTS idx_incidents_severity ON incidents (severity);
CREATE INDEX IF NOT EXISTS idx_incidents_type ON incidents (incident_type);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents (status);
CREATE INDEX IF NOT EXISTS idx_incidents_created_at ON incidents (created_at DESC);

-- -----------------------------------------------------------------------------
-- Long-Term Memory: Historical Operational Records (pgvector-enabled)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS long_term_memory (
    id              UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    incident_id     TEXT,
    cluster_name    TEXT NOT NULL,
    memory_type     TEXT NOT NULL,
    content         TEXT NOT NULL,
    -- 384 = BAAI/bge-small-en-v1.5 (local FastEmbed). Change to 1536 for Gemini/OpenAI.
    embedding       vector(384),
    metadata        JSONB DEFAULT '{}',
    success         BOOLEAN,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ltm_embedding
    ON long_term_memory USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 50);

CREATE INDEX IF NOT EXISTS idx_ltm_cluster ON long_term_memory (cluster_name);
CREATE INDEX IF NOT EXISTS idx_ltm_type ON long_term_memory (memory_type);

-- -----------------------------------------------------------------------------
-- Short-Term Memory: Active Workflow State (TTL-based)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS short_term_memory (
    id              UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    session_id      TEXT NOT NULL,
    incident_id     TEXT,
    state_key       TEXT NOT NULL,
    state_value     JSONB NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_stm_session ON short_term_memory (session_id);
CREATE INDEX IF NOT EXISTS idx_stm_expires ON short_term_memory (expires_at);

-- -----------------------------------------------------------------------------
-- Evaluation: AI Judge Scorecard Records
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS evaluation_records (
    id                      UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    incident_id             TEXT,
    evaluation_run_id       TEXT NOT NULL,
    judge_model             TEXT NOT NULL,
    severity_score          FLOAT,
    retrieval_relevance     FLOAT,
    remediation_quality     FLOAT,
    hallucination_risk      FLOAT,
    operational_safety      FLOAT,
    escalation_quality      FLOAT,
    tool_usage_correctness  FLOAT,
    reasoning_quality       FLOAT,
    overall_score           FLOAT,
    judge_reasoning         TEXT,
    pass_fail               TEXT,
    created_at              TIMESTAMPTZ DEFAULT NOW(),
    metadata                JSONB DEFAULT '{}'
);

-- -----------------------------------------------------------------------------
-- Cluster Registry
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cluster_registry (
    id                   UUID DEFAULT uuid_generate_v4() PRIMARY KEY,
    cluster_name         TEXT UNIQUE NOT NULL,
    business_criticality TEXT NOT NULL,
    region               TEXT,
    namespaces           JSONB DEFAULT '[]',
    workloads            JSONB DEFAULT '[]',
    metadata             JSONB DEFAULT '{}',
    created_at           TIMESTAMPTZ DEFAULT NOW()
);

INSERT INTO cluster_registry (cluster_name, business_criticality, region, namespaces, workloads, metadata)
VALUES
    ('payment-prod', 'CRITICAL', 'us-east-1',
     '["payments","fraud-detection","ledger","gateway"]',
     '["payment-service","fraud-detector","ledger-api","payment-gateway"]',
     '{"sla_uptime":"99.999%","on_call_team":"payments-sre","pagerduty_service":"payments-prod"}'),
    ('customer-api-prod', 'HIGH', 'us-west-2',
     '["customer-api","auth","profile","notifications"]',
     '["customer-api","auth-service","profile-service","notification-worker"]',
     '{"sla_uptime":"99.99%","on_call_team":"platform-sre","pagerduty_service":"customer-api"}'),
    ('analytics-prod', 'MEDIUM', 'eu-west-1',
     '["analytics","etl","reporting","spark"]',
     '["analytics-api","etl-worker","report-generator","spark-operator"]',
     '{"sla_uptime":"99.9%","on_call_team":"data-sre","pagerduty_service":"analytics"}'),
    ('monitoring-cluster', 'HIGH', 'us-east-1',
     '["monitoring","alerting","tracing","logging"]',
     '["prometheus","grafana","alertmanager","loki","tempo"]',
     '{"sla_uptime":"99.99%","on_call_team":"platform-sre","pagerduty_service":"monitoring"}'),
    ('ml-serving-prod', 'HIGH', 'us-west-2',
     '["ml-serving","feature-store","model-registry","inference"]',
     '["triton-inference","feature-server","model-registry","inference-gateway"]',
     '{"sla_uptime":"99.9%","on_call_team":"ml-platform-sre","pagerduty_service":"ml-serving"}')
ON CONFLICT (cluster_name) DO NOTHING;
