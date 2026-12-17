-- =============================================================================
-- Migration: embed with a local model (384 dims) instead of OpenAI (1536 dims)
-- =============================================================================
--
-- Run this once against an existing database that was created with the old
-- vector(1536) schema, then re-index:
--
--   psql "$DATABASE_URL" -f docker/migrations/001_local_embeddings_384.sql
--   python -m rag.pipeline              # or: make index-runbooks
--
-- The migration drops existing embeddings because vectors from different
-- models are not comparable. Runbook content is preserved and re-embedded;
-- long-term memory rows keep their text and are re-embedded on next write.
-- =============================================================================

BEGIN;

-- RAG runbook chunks --------------------------------------------------------
DROP INDEX IF EXISTS idx_runbook_chunks_embedding;

ALTER TABLE runbook_chunks
    ALTER COLUMN embedding TYPE vector(384) USING NULL::vector(384);

CREATE INDEX IF NOT EXISTS idx_runbook_chunks_embedding
    ON runbook_chunks USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 100);

-- Long-term memory ----------------------------------------------------------
DROP INDEX IF EXISTS idx_ltm_embedding;

ALTER TABLE long_term_memory
    ALTER COLUMN embedding TYPE vector(384) USING NULL::vector(384);

CREATE INDEX IF NOT EXISTS idx_ltm_embedding
    ON long_term_memory USING ivfflat (embedding vector_cosine_ops)
    WITH (lists = 50);

COMMIT;

-- After this migration, re-index the runbooks so every row has an embedding:
--   python -m rag.pipeline
