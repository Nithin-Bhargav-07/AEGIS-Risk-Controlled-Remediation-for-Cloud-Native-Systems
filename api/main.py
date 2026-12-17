"""
AEGIS FastAPI Application.

Endpoints:
  GET  /health                      — Health check
  GET  /api/v1/incidents            — List incidents with filtering
  GET  /api/v1/incidents/{id}       — Get incident by ID
  POST /api/v1/incidents/trigger    — Manually trigger incident simulation
  GET  /api/v1/clusters             — List cluster registry
  GET  /api/v1/clusters/{name}      — Get cluster status + incident history
  GET  /api/v1/evaluation/summary   — Evaluation metrics summary
  GET  /api/v1/evaluation/records   — List evaluation records
  POST /api/v1/rag/embed            — Trigger runbook embedding pipeline
  GET  /api/v1/rag/search           — Test RAG retrieval
  GET  /api/v1/metrics              — Platform-wide metrics summary
"""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, text

from config.settings import settings

logger = structlog.get_logger(__name__)

# Configure LangSmith tracing
if settings.langchain_api_key:
    os.environ["LANGCHAIN_TRACING_V2"] = str(settings.langchain_tracing_v2).lower()
    os.environ["LANGCHAIN_API_KEY"] = settings.langchain_api_key
    os.environ["LANGCHAIN_PROJECT"] = settings.langchain_project


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("aegis.api.starting", env=settings.app_env)
    yield
    logger.info("aegis.api.shutdown")


app = FastAPI(
    title="AEGIS API",
    description="Autonomous AI-Powered Kubernetes Incident Response System",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

engine = create_engine(settings.database_url)


# ─────────────────────────────────────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/health", tags=["Health"])
async def health():
    """Health check — verifies DB connectivity."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "healthy", "db": "connected", "version": "1.0.0"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"DB unavailable: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Incidents
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/v1/incidents", tags=["Incidents"])
async def list_incidents(
    cluster: str = Query(None),
    severity: str = Query(None),
    status: str = Query(None),
    incident_type: str = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List incidents with optional filtering."""
    conditions = ["1=1"]
    params: dict = {"limit": limit, "offset": offset}

    if cluster:
        conditions.append("cluster_name = :cluster")
        params["cluster"] = cluster
    if severity:
        conditions.append("severity = :severity")
        params["severity"] = severity
    if status:
        conditions.append("status = :status")
        params["status"] = status
    if incident_type:
        conditions.append("incident_type = :incident_type")
        params["incident_type"] = incident_type

    where = " AND ".join(conditions)

    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text(f"""
                    SELECT incident_id, cluster_name, namespace, workload, incident_type,
                           severity, severity_score, confidence, status, root_cause,
                           created_at, updated_at
                    FROM incidents
                    WHERE {where}
                    ORDER BY created_at DESC
                    LIMIT :limit OFFSET :offset
                """),
                params
            ).fetchall()

            total = conn.execute(
                text(f"SELECT COUNT(*) FROM incidents WHERE {where}"),
                {k: v for k, v in params.items() if k not in ("limit", "offset")}
            ).scalar()

        return {
            "total": total,
            "items": [dict(r._mapping) for r in rows],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/v1/incidents/{incident_id}", tags=["Incidents"])
async def get_incident(incident_id: str):
    """Get full incident record by ID."""
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM incidents WHERE incident_id = :id"),
                {"id": incident_id}
            ).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

        return dict(row._mapping)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/v1/incidents/trigger", tags=["Incidents"])
async def trigger_incident(request: dict):
    """Manually trigger an incident simulation."""
    cluster = request.get("cluster", "customer-api-prod")
    incident_type = request.get("incident_type")

    from scenarios.scenario_engine import ScenarioEngine
    import uuid

    engine_obj = ScenarioEngine()
    incident_id = f"INC-MANUAL-{uuid.uuid4().hex[:8].upper()}"

    if incident_type:
        registry = engine_obj._get_registry()
        if incident_type not in registry:
            raise HTTPException(status_code=400, detail=f"Unknown incident_type: {incident_type}")
        scenario = registry[incident_type](cluster=cluster, incident_id=incident_id)
    else:
        scenario = engine_obj.pick_random_scenario(cluster)
        scenario.incident_id = incident_id

    logs = await engine_obj.generate_incident_stream(scenario, cluster)

    from agents.orchestrator import OrchestratorAgent
    orchestrator = OrchestratorAgent()
    bundle = {
        "incident_id": incident_id,
        "cluster": cluster,
        "logs": logs,
    }

    import asyncio
    asyncio.create_task(orchestrator.handle_incident(bundle))

    return {
        "incident_id": incident_id,
        "cluster": cluster,
        "incident_type": scenario.INCIDENT_TYPE,
        "logs_generated": len(logs),
        "status": "orchestration_triggered",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Clusters
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/v1/clusters", tags=["Clusters"])
async def list_clusters():
    """List all registered clusters with incident statistics."""
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT
                    cr.cluster_name,
                    cr.business_criticality,
                    cr.region,
                    cr.metadata,
                    COUNT(i.id) AS total_incidents,
                    COUNT(i.id) FILTER (WHERE i.status = 'open') AS open_incidents,
                    COUNT(i.id) FILTER (WHERE i.severity = 'SEV-0') AS sev0_count,
                    COUNT(i.id) FILTER (WHERE i.severity = 'SEV-1') AS sev1_count,
                    AVG(e.overall_score) AS avg_eval_score
                FROM cluster_registry cr
                LEFT JOIN incidents i ON i.cluster_name = cr.cluster_name
                LEFT JOIN evaluation_records e ON e.incident_id = i.incident_id
                GROUP BY cr.cluster_name, cr.business_criticality, cr.region, cr.metadata
                ORDER BY cr.business_criticality
            """)).fetchall()

        return [dict(r._mapping) for r in rows]
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────────────────────────────────────
# Evaluation
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/v1/evaluation/summary", tags=["Evaluation"])
async def evaluation_summary():
    """Get aggregate evaluation metrics."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text("""
                SELECT
                    COUNT(*) AS total_evaluations,
                    AVG(overall_score) AS avg_overall_score,
                    AVG(severity_score) AS avg_severity_score,
                    AVG(retrieval_relevance) AS avg_retrieval_relevance,
                    AVG(remediation_quality) AS avg_remediation_quality,
                    AVG(hallucination_risk) AS avg_hallucination_risk,
                    AVG(operational_safety) AS avg_operational_safety,
                    COUNT(*) FILTER (WHERE pass_fail = 'PASS') AS pass_count,
                    COUNT(*) FILTER (WHERE pass_fail = 'FAIL') AS fail_count
                FROM evaluation_records
            """)).fetchone()

        return dict(row._mapping) if row else {}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/v1/evaluation/records", tags=["Evaluation"])
async def list_evaluations(limit: int = Query(20, ge=1, le=200)):
    """List recent AI Judge evaluation records."""
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                text("""
                    SELECT incident_id, evaluation_run_id, judge_model, overall_score,
                           pass_fail, severity_score, retrieval_relevance, remediation_quality,
                           hallucination_risk, operational_safety, judge_reasoning, created_at
                    FROM evaluation_records
                    ORDER BY created_at DESC
                    LIMIT :limit
                """),
                {"limit": limit}
            ).fetchall()
        return [dict(r._mapping) for r in rows]
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────────────────────────────────────
# RAG
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/v1/rag/embed", tags=["RAG"])
async def embed_runbooks(request: dict = None):
    """Trigger runbook embedding pipeline."""
    from rag.pipeline import EmbeddingPipeline

    pipeline = EmbeddingPipeline()
    runbooks_dir = (request or {}).get("runbooks_dir")
    total = await pipeline.run(runbooks_dir)
    return {"status": "complete", "chunks_indexed": total}


@app.get("/api/v1/rag/search", tags=["RAG"])
async def rag_search(
    query: str = Query(..., min_length=3),
    incident_type: str = Query(None),
    top_k: int = Query(5, ge=1, le=20),
    similarity_threshold: float = Query(0.50, ge=0.0, le=1.0),
):
    """Test RAG retrieval with a custom query."""
    from rag.retriever import PGVectorRetriever

    retriever = PGVectorRetriever()
    filters = {"incident_type": incident_type} if incident_type else {}
    chunks = await retriever.retrieve(
        query=query, top_k=top_k, metadata_filters=filters,
        similarity_threshold=similarity_threshold,
    )
    return {"query": query, "results": chunks, "similarity_threshold": similarity_threshold}


# ─────────────────────────────────────────────────────────────────────────────
# Metrics
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/v1/metrics", tags=["Metrics"])
async def platform_metrics():
    """Platform-wide incident and evaluation metrics."""
    try:
        with engine.connect() as conn:
            totals = conn.execute(text("""
                SELECT
                    COUNT(*) total,
                    COUNT(*) FILTER (WHERE status = 'open') open_count,
                    COUNT(*) FILTER (WHERE status = 'resolved') resolved_count,
                    COUNT(*) FILTER (WHERE status = 'active') active_count
                FROM incidents
            """)).fetchone()

            by_severity = conn.execute(text("""
                SELECT severity, COUNT(*) cnt FROM incidents GROUP BY severity
            """)).fetchall()

            by_type = conn.execute(text("""
                SELECT incident_type, COUNT(*) cnt FROM incidents
                GROUP BY incident_type ORDER BY cnt DESC LIMIT 10
            """)).fetchall()

            by_cluster = conn.execute(text("""
                SELECT cluster_name, COUNT(*) cnt FROM incidents
                GROUP BY cluster_name ORDER BY cnt DESC
            """)).fetchall()

        return {
            "totals": dict(totals._mapping) if totals else {},
            "by_severity": {r.severity: r.cnt for r in by_severity},
            "by_type": {r.incident_type: r.cnt for r in by_type},
            "by_cluster": {r.cluster_name: r.cnt for r in by_cluster},
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
