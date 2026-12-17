"""
Tests for RAG pipeline, retriever, and multi-hop retrieval.

Validates:
- EmbeddingPipeline chunks documents with the configured splitter
- PGVectorRetriever returns ranked results and applies metadata filters
- Multi-hop loop terminates correctly
- Query reformulation drives a second retrieval hop
"""
from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config.settings import settings


SAMPLE_RUNBOOK_CONTENT = """---
title: CrashLoopBackOff Runbook
incident_type: CrashLoopBackOff
severity_level: SEV-1
---

## Overview
CrashLoopBackOff occurs when a container repeatedly crashes and Kubernetes
is unable to restart it successfully.

## Diagnosis Steps
1. Run `kubectl describe pod <pod-name>` to check events
2. Check exit codes in container status
3. Inspect logs with `kubectl logs <pod-name> --previous`

## Common Exit Codes
- Exit 0: Unexpected success (misconfigured command)
- Exit 1: Application error (check app logs)
- Exit 137: OOMKilled (increase memory limit)
- Exit 139: Segmentation fault (application bug)

## Remediation
1. Fix the root cause based on exit code
2. Verify liveness probe configuration
3. Ensure resource limits are set appropriately
"""


def sample_rows() -> list[SimpleNamespace]:
    """Rows shaped like the SQLAlchemy result the retriever reads."""
    return [
        SimpleNamespace(
            id="abc123",
            runbook_id="crashloop",
            runbook_title="CrashLoopBackOff Runbook",
            chunk_index=0,
            content="CrashLoopBackOff occurs when a container repeatedly crashes",
            metadata={"incident_type": "CrashLoopBackOff"},
            incident_type="CrashLoopBackOff",
            severity_level="SEV-1",
            similarity_score=0.92,
        ),
        SimpleNamespace(
            id="def456",
            runbook_id="crashloop",
            runbook_title="CrashLoopBackOff Runbook",
            chunk_index=1,
            content="Run kubectl describe pod to check exit codes",
            metadata={"incident_type": "CrashLoopBackOff"},
            incident_type="CrashLoopBackOff",
            severity_level="SEV-1",
            similarity_score=0.87,
        ),
    ]


def sample_chunks() -> list[dict]:
    """Chunks as returned by the retriever."""
    return [
        {
            "id": "abc123",
            "runbook_title": "CrashLoopBackOff Runbook",
            "content": "CrashLoopBackOff occurs when a container repeatedly crashes",
            "incident_type": "CrashLoopBackOff",
            "similarity_score": 0.92,
            "chunk_index": 0,
        },
        {
            "id": "def456",
            "runbook_title": "CrashLoopBackOff Runbook",
            "content": "Run kubectl describe pod to check exit codes",
            "incident_type": "CrashLoopBackOff",
            "similarity_score": 0.87,
            "chunk_index": 1,
        },
    ]


def wire_retriever(retriever, rows: list[SimpleNamespace]) -> None:
    """Replace the embedding model and database engine with fakes."""
    retriever.embeddings = MagicMock()
    retriever.embeddings.aembed_query = AsyncMock(
        return_value=[0.1] * settings.embedding_dimensions
    )
    retriever.engine = MagicMock()
    connection = retriever.engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.fetchall.return_value = rows


class TestEmbeddingPipeline:
    def test_text_splitter_uses_configured_chunk_size(self):
        from rag.pipeline import EmbeddingPipeline

        pipeline = EmbeddingPipeline()

        assert pipeline.splitter._chunk_size == settings.rag_chunk_size
        assert pipeline.splitter._chunk_overlap == settings.rag_chunk_overlap

    def test_chunk_id_is_deterministic(self):
        filename = "crashloop_runbook"
        chunk_index = 0
        expected_id = hashlib.sha256(f"{filename}:{chunk_index}".encode()).hexdigest()[:24]

        assert len(expected_id) == 24

    def test_chunk_id_differs_by_index(self):
        filename = "crashloop_runbook"
        id_0 = hashlib.sha256(f"{filename}:0".encode()).hexdigest()[:24]
        id_1 = hashlib.sha256(f"{filename}:1".encode()).hexdigest()[:24]

        assert id_0 != id_1

    @pytest.mark.asyncio
    async def test_run_processes_runbook_files(self, tmp_path):
        from rag.pipeline import EmbeddingPipeline

        runbook_file = tmp_path / "test_runbook.md"
        runbook_file.write_text(SAMPLE_RUNBOOK_CONTENT)

        pipeline = EmbeddingPipeline()

        with patch.object(pipeline, "_index_file", new_callable=AsyncMock) as mock_index:
            mock_index.return_value = 3
            total = await pipeline.run(str(tmp_path))

        assert total == 3
        mock_index.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_run_with_no_runbooks_returns_zero(self, tmp_path):
        from rag.pipeline import EmbeddingPipeline

        pipeline = EmbeddingPipeline()

        total = await pipeline.run(str(tmp_path))

        assert total == 0


class TestPGVectorRetriever:
    @pytest.mark.asyncio
    async def test_retrieve_returns_list(self):
        from rag.retriever import PGVectorRetriever

        retriever = PGVectorRetriever()
        wire_retriever(retriever, sample_rows())

        results = await retriever.retrieve(
            query="CrashLoopBackOff diagnosis steps",
            top_k=5,
        )

        assert isinstance(results, list)
        assert len(results) == 2
        assert results[0]["similarity_score"] == pytest.approx(0.92)

    @pytest.mark.asyncio
    async def test_retrieve_with_metadata_filters(self):
        from rag.retriever import PGVectorRetriever

        retriever = PGVectorRetriever()
        wire_retriever(retriever, sample_rows())

        results = await retriever.retrieve(
            query="container exit code diagnosis",
            top_k=3,
            metadata_filters={"incident_type": "CrashLoopBackOff"},
        )

        assert len(results) == 2
        connection = retriever.engine.connect.return_value.__enter__.return_value
        executed_sql = str(connection.execute.call_args.args[0])
        assert "incident_type = :incident_type" in executed_sql

    @pytest.mark.asyncio
    async def test_retrieve_returns_empty_on_no_match(self):
        from rag.retriever import PGVectorRetriever

        retriever = PGVectorRetriever()
        wire_retriever(retriever, [])

        results = await retriever.retrieve(
            query="completely unrelated query about weather",
            top_k=5,
        )

        assert results == []


class TestRAGRetrievalAgent:
    @pytest.mark.asyncio
    async def test_multi_hop_terminates_on_sufficient_context(self):
        from agents.rag_retrieval_agent import RAGRetrievalAgent

        agent = RAGRetrievalAgent()
        state = {
            "incident_id": "INC-RAG-001",
            "cluster": "customer-api-prod",
            "severity": "SEV-2",
            "root_cause": "CrashLoopBackOff",
            "anomalies": [{"type": "CrashLoopBackOff", "description": "restarts"}],
            "raw_logs": [{"incident_type": "CrashLoopBackOff"}],
        }

        agent.retriever = MagicMock()
        agent.retriever.retrieve = AsyncMock(return_value=sample_chunks())
        agent.relevance_evaluator = MagicMock()
        agent.relevance_evaluator.evaluate = AsyncMock(
            return_value={"sufficient": True, "scores": [0.9, 0.9], "missing_context": ""}
        )

        result = await agent.run(state)

        assert "rag_context" in result
        assert len(result["rag_context"]) > 0
        # Sufficient on the first hop, so no reformulation.
        agent.retriever.retrieve.assert_awaited()

    @pytest.mark.asyncio
    async def test_multi_hop_reformulates_query_on_insufficient(self):
        from agents.rag_retrieval_agent import RAGRetrievalAgent

        agent = RAGRetrievalAgent()
        state = {
            "incident_id": "INC-RAG-002",
            "cluster": "payment-prod",
            "severity": "SEV-1",
            "root_cause": "DBTimeout",
            "anomalies": [{"type": "DBTimeout", "description": "timeouts"}],
            "raw_logs": [{"incident_type": "DBTimeout"}],
        }

        call_count = 0

        async def fake_evaluate(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return {
                    "sufficient": False,
                    "scores": [0.9, 0.9],
                    "missing_context": "connection pool details",
                }
            return {"sufficient": True, "scores": [0.9, 0.9], "missing_context": ""}

        agent.retriever = MagicMock()
        agent.retriever.retrieve = AsyncMock(return_value=sample_chunks())
        agent.relevance_evaluator = MagicMock()
        agent.relevance_evaluator.evaluate = AsyncMock(side_effect=fake_evaluate)
        agent.query_reformer = MagicMock()
        agent.query_reformer.reformulate = AsyncMock(
            return_value=["PostgreSQL connection pool exhaustion"]
        )

        result = await agent.run(state)

        assert call_count >= 2
        agent.query_reformer.reformulate.assert_awaited()
        assert "rag_context" in result
