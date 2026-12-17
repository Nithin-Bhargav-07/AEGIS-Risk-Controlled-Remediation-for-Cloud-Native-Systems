"""
Long-Term Memory — PostgreSQL + pgvector semantic memory for operational history.

Stores incident resolutions, operational patterns, and cluster history.
Enables semantic search via embedding similarity — used by Correlation and Decision agents.

Schema: long_term_memory (incident_id, cluster_name, memory_type, content, embedding, metadata)
"""
from __future__ import annotations

import json

import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from aegis.llm.embeddings import build_embeddings
from config.settings import settings

logger = structlog.get_logger(__name__)


class LongTermMemory:
    """PostgreSQL + pgvector long-term operational memory with semantic search."""

    def __init__(self):
        self.engine = create_engine(settings.database_url)
        # Provider-neutral: local FastEmbed by default, Gemini optional.
        self.embeddings = build_embeddings()

    async def store_incident_resolution(
        self,
        incident_id: str,
        cluster: str,
        incident_type: str,
        severity: str,
        remediation: dict,
        summary: str,
        success: bool,
    ):
        """Embed and store an incident resolution for future semantic retrieval."""
        content = (
            f"Incident: {incident_type} on cluster {cluster} (severity: {severity})\n"
            f"Root cause: {remediation.get('root_cause', 'unknown')}\n"
            f"Actions: {json.dumps([a.get('action') for a in remediation.get('immediate_actions', [])])}\n"
            f"Outcome: {'successful' if success else 'failed'}\n"
            f"Summary: {summary[:400]}"
        )

        try:
            embedding = await self.embeddings.aembed_query(content)
            vec_str = f"[{','.join(map(str, embedding))}]"

            with self.engine.connect() as conn:
                conn.execute(
                    text("""
                        INSERT INTO long_term_memory
                            (incident_id, cluster_name, memory_type, content,
                             embedding, metadata, success)
                        VALUES
                            (:iid, :cluster, 'remediation', :content,
                             CAST(:emb AS vector), CAST(:meta AS jsonb), :success)
                    """),
                    {
                        "iid": incident_id,
                        "cluster": cluster,
                        "content": content,
                        "emb": vec_str,
                        "meta": json.dumps({
                            "incident_type": incident_type,
                            "severity": severity,
                            "remediation": remediation,
                        }, default=str),
                        "success": success,
                    }
                )
                conn.commit()

            logger.info("ltm.stored", incident_id=incident_id, success=success)

        except SQLAlchemyError as e:
            logger.error("ltm.store_failed", error=str(e))

    async def search_similar_incidents(
        self,
        cluster: str,
        fault_description: str,
        limit: int = 10,
    ) -> list[dict]:
        """Semantic similarity search for historically similar incidents.

        The query is built from an observed fault description, never from the
        ground-truth scenario label.
        """
        query = f"Kubernetes {fault_description} incident remediation on cluster {cluster}"
        try:
            embedding = await self.embeddings.aembed_query(query)
            vec_str = f"[{','.join(map(str, embedding))}]"

            with self.engine.connect() as conn:
                rows = conn.execute(
                    text(f"""
                        SELECT
                            incident_id, cluster_name, content, metadata, success, created_at,
                            1 - (embedding <=> '{vec_str}'::vector) AS similarity
                        FROM long_term_memory
                        WHERE memory_type = 'remediation'
                        ORDER BY embedding <=> '{vec_str}'::vector
                        LIMIT :limit
                    """),
                    {"limit": limit}
                ).fetchall()

            results = []
            for row in rows:
                meta = row.metadata
                if isinstance(meta, str):
                    meta = json.loads(meta or "{}")
                results.append({
                    "incident_id": row.incident_id,
                    "cluster": row.cluster_name,
                    "content": row.content[:300],
                    "metadata": meta,
                    "success": row.success,
                    "created_at": str(row.created_at),
                    "similarity": float(row.similarity),
                    "pattern": meta.get("incident_type", "unknown"),
                })
            return results

        except SQLAlchemyError as e:
            logger.error("ltm.search_failed", error=str(e))
            return []

    async def get_cluster_history(self, cluster: str, limit: int = 20) -> list[dict]:
        """Retrieve recent operational history for a cluster."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text("""
                        SELECT incident_id, memory_type, content, success, created_at
                        FROM long_term_memory
                        WHERE cluster_name = :cluster
                        ORDER BY created_at DESC LIMIT :limit
                    """),
                    {"cluster": cluster, "limit": limit}
                ).fetchall()

            return [
                {
                    "incident_id": r.incident_id,
                    "memory_type": r.memory_type,
                    "content": r.content[:200],
                    "success": r.success,
                    "created_at": str(r.created_at),
                }
                for r in rows
            ]
        except SQLAlchemyError as e:
            logger.error("ltm.history_failed", error=str(e))
            return []
