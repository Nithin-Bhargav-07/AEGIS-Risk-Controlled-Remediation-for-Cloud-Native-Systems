"""
PGVector Retriever — cosine similarity search with metadata filtering.
"""
from __future__ import annotations

import json
from typing import Optional

import structlog
from sqlalchemy import create_engine, text

from aegis.llm.embeddings import build_embeddings
from config.settings import settings

logger = structlog.get_logger(__name__)


class PGVectorRetriever:
    """Retrieves runbook chunks from PostgreSQL + pgvector via cosine similarity."""

    def __init__(self):
        # Provider-neutral: local FastEmbed by default, Gemini optional.
        self.embeddings = build_embeddings()
        self.engine = create_engine(settings.database_url)

    async def retrieve(
        self,
        query: str,
        top_k: int = 5,
        metadata_filters: Optional[dict] = None,
        similarity_threshold: Optional[float] = None,
    ) -> list[dict]:
        """Retrieve relevant chunks using cosine similarity + optional metadata filters."""
        if similarity_threshold is None:
            similarity_threshold = settings.rag_similarity_threshold
        query_vector = await self.embeddings.aembed_query(query)
        vec_str = f"[{','.join(map(str, query_vector))}]"

        # Build dynamic WHERE clause
        conditions = [f"1 - (embedding <=> '{vec_str}'::vector) >= {similarity_threshold}"]
        params: dict = {"top_k": top_k}

        filters = metadata_filters or {}
        if filters.get("incident_type"):
            conditions.append("incident_type = :incident_type")
            params["incident_type"] = filters["incident_type"]
        if filters.get("severity_level"):
            conditions.append("severity_level = :severity_level")
            params["severity_level"] = filters["severity_level"]
        if filters.get("cluster_scope"):
            conditions.append("(cluster_scope = :cluster_scope OR cluster_scope IS NULL)")
            params["cluster_scope"] = filters["cluster_scope"]

        where = " AND ".join(conditions)

        sql = f"""
            SELECT
                id, runbook_id, runbook_title, chunk_index, content,
                metadata, incident_type, severity_level,
                1 - (embedding <=> '{vec_str}'::vector) AS similarity_score
            FROM runbook_chunks
            WHERE {where}
            ORDER BY embedding <=> '{vec_str}'::vector
            LIMIT :top_k
        """

        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(sql), params).fetchall()

            chunks = []
            for row in rows:
                meta = row.metadata
                if isinstance(meta, str):
                    meta = json.loads(meta or "{}")
                chunks.append({
                    "id": str(row.id),
                    "runbook_id": row.runbook_id,
                    "runbook_title": row.runbook_title,
                    "chunk_index": row.chunk_index,
                    "content": row.content,
                    "metadata": meta,
                    "incident_type": row.incident_type,
                    "severity_level": row.severity_level,
                    "similarity_score": float(row.similarity_score),
                })

            logger.debug("retriever.results", query=query[:80], count=len(chunks),
                        top_score=chunks[0]["similarity_score"] if chunks else 0)
            return chunks

        except Exception as e:
            logger.error("retriever.failed", error=str(e), query=query[:80])
            return []
