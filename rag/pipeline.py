"""
RAG Embedding Pipeline.

Indexes SME operational runbooks from /rag/runbooks/ into PostgreSQL + pgvector.

Pipeline stages:
  1. Load .md runbooks from disk
  2. Extract YAML frontmatter metadata
  3. Chunk with semantic-aware RecursiveCharacterTextSplitter
  4. Embed each chunk with the configured embedding provider (local bge-small by default)
  5. Upsert into runbook_chunks table with vector + metadata
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import structlog
from langchain_text_splitters import RecursiveCharacterTextSplitter
from sqlalchemy import create_engine, text

from aegis.llm.embeddings import build_embeddings
from config.settings import settings

logger = structlog.get_logger(__name__)

INCIDENT_TYPE_MAP = {
    "crashloop": "CrashLoopBackOff",
    "oomkilled": "OOMKilled",
    "oom_": "OOMKilled",
    "memory_leak": "MemoryLeak",
    "disk_pressure": "DiskPressure",
    "api_latency": "APILatencySpike",
    "db_timeout": "DBTimeout",
    "rbac": "RBACUnauthorized",
    "helm": "HelmRollbackFailure",
    "service_mesh": "ServiceMeshNetworkIssue",
    "network": "ServiceMeshNetworkIssue",
    "cascading": "CascadingFailure",
    "dns": "DNSResolutionFailure",
    "cpu_throttl": "CPUThrottling",
    "pod_eviction": "PodEviction",
    "api_server": "APIServerDegradation",
}


class EmbeddingPipeline:
    """
    Full RAG indexing pipeline for SME operational runbooks.
    Designed to be idempotent — safe to re-run without duplicating chunks.
    """

    def __init__(self):
        # Provider-neutral: local FastEmbed by default, Gemini optional.
        self.embeddings = build_embeddings()
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=settings.rag_chunk_size,
            chunk_overlap=settings.rag_chunk_overlap,
            separators=["\n## ", "\n### ", "\n#### ", "\n\n", "\n", " "],
            keep_separator=True,
        )
        self.engine = create_engine(settings.database_url)

    async def run(self, runbooks_dir: str | None = None) -> int:
        """Index all runbooks. Returns total chunk count."""
        if runbooks_dir is None:
            runbooks_dir = Path(__file__).parent / "runbooks"

        path = Path(runbooks_dir)
        files = sorted(path.glob("*.md"))

        if not files:
            logger.warning("embedding_pipeline.no_runbooks", directory=str(path))
            return 0

        logger.info("embedding_pipeline.start", runbooks=len(files))
        total = 0

        for f in files:
            n = await self._index_file(f)
            total += n
            logger.info("embedding_pipeline.indexed", file=f.name, chunks=n)

        logger.info("embedding_pipeline.complete", total_chunks=total)
        return total

    async def _index_file(self, path: Path) -> int:
        content = path.read_text(encoding="utf-8")
        metadata = self._extract_metadata(content, path.stem)
        chunks = self.splitter.split_text(content)

        if not chunks:
            return 0

        # Batch embed
        vectors = await self.embeddings.aembed_documents(chunks)

        with self.engine.connect() as conn:
            for i, (chunk, vector) in enumerate(zip(chunks, vectors)):
                chunk_id = hashlib.sha256(
                    f"{path.stem}:{i}".encode()
                ).hexdigest()[:24]

                conn.execute(
                    text("""
                        INSERT INTO runbook_chunks
                            (id, runbook_id, runbook_title, chunk_index, content,
                             embedding, metadata, incident_type, severity_level, cluster_scope)
                        VALUES
                            (:id, :runbook_id, :title, :idx, :content,
                             CAST(:emb AS vector), CAST(:meta AS jsonb), :itype, :slevel, :cscope)
                        ON CONFLICT (id) DO UPDATE
                            SET content = EXCLUDED.content,
                                embedding = EXCLUDED.embedding,
                                updated_at = NOW()
                    """),
                    {
                        "id": chunk_id,
                        "runbook_id": path.stem,
                        "title": metadata.get("title", path.stem),
                        "idx": i,
                        "content": chunk,
                        "emb": f"[{','.join(map(str, vector))}]",
                        "meta": json.dumps(metadata),
                        "itype": metadata.get("incident_type"),
                        "slevel": metadata.get("severity_level"),
                        "cscope": metadata.get("cluster_scope"),
                    }
                )
            conn.commit()

        return len(chunks)

    def _extract_metadata(self, content: str, stem: str) -> dict:
        meta: dict = {
            "title": stem.replace("_", " ").replace("-", " ").title(),
            "incident_type": None,
            "severity_level": None,
            "cluster_scope": None,
            "runbook_version": "1.0",
        }

        # Parse YAML frontmatter
        if content.startswith("---"):
            try:
                import yaml
                end = content.index("---", 3)
                fm = yaml.safe_load(content[3:end])
                if isinstance(fm, dict):
                    meta.update(fm)
            except Exception:
                pass

        # Infer incident_type from filename
        if not meta["incident_type"]:
            stem_lower = stem.lower()
            for key, value in INCIDENT_TYPE_MAP.items():
                if key in stem_lower:
                    meta["incident_type"] = value
                    break

        return meta


if __name__ == "__main__":
    pipeline = EmbeddingPipeline()
    asyncio.run(pipeline.run())
