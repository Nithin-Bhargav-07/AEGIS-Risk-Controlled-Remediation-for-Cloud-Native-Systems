"""
RAG Retrieval Agent — True Agentic RAG with multi-hop retrieval.

This agent does NOT perform simple top-k retrieval. Instead:
  1. Generates optimized queries from the observed evidence
  2. Retrieves semantically (no ground-truth label filter)
  3. Evaluates retrieval relevance using LLM
  4. Reformulates queries and retrieves again if insufficient
  5. Repeats up to RAG_MAX_RETRIEVAL_HOPS times

The query policy is label-free: queries are built from anomaly descriptions and
severity, not from ``incident_type``. Filtering runbooks by the ground-truth
scenario label would leak the answer into the retrieval path.

Inputs:  IncidentState.anomalies, parsed_events, severity, cluster, correlated_incidents
Outputs: IncidentState.rag_context
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings
from rag.retriever import PGVectorRetriever
from rag.query_reformer import QueryReformer
from rag.relevance_evaluator import RelevanceEvaluator

logger = structlog.get_logger(__name__)

QUERY_GEN_PROMPT = """You are an expert Kubernetes SRE RAG query strategist.

Based on the incident context, generate optimized retrieval queries to find relevant runbooks.

Return JSON:
{
  "primary_query": "specific technical query targeting the core issue",
  "secondary_queries": ["fallback query 1", "fallback query 2"],
  "metadata_filters": {
    "severity_level": "null (do not filter by severity for breadth)"
  },
  "reasoning": "why these queries"
}

Make queries operational and SRE-focused. Include Kubernetes resource names.
"""


class RAGRetrievalAgent:
    """
    Agentic RAG with dynamic query generation, relevance evaluation,
    and multi-hop retrieval until sufficient context is gathered.
    """

    def __init__(self):
        self.llm = build_chat_model(temperature=0)
        self.retriever = PGVectorRetriever()
        self.query_reformer = QueryReformer()
        self.relevance_evaluator = RelevanceEvaluator()

    async def run(self, state: dict) -> dict:
        incident_id = state.get("incident_id")
        cluster = state.get("cluster", "unknown")
        severity = state.get("severity", "SEV-3")
        anomalies = state.get("anomalies", [])
        parsed_events = state.get("parsed_events", [])
        fault_summary = self._summarise_evidence(anomalies, parsed_events)

        logger.info("rag_agent.start", incident_id=incident_id,
                    evidence_terms=len(fault_summary.split()))

        # Step 1: Generate initial queries
        queries = await self._gen_queries(fault_summary, severity, cluster, anomalies)
        current_queries = [queries["primary_query"]] + queries.get("secondary_queries", [])[:2]
        metadata_filters = queries.get("metadata_filters", {})

        all_chunks: list[dict] = []
        seen_ids: set[str] = set()

        # Step 2: Multi-hop retrieval loop
        for hop in range(1, settings.rag_max_retrieval_hops + 1):
            new_chunks = []
            for query in current_queries[:2]:
                retrieved = await self.retriever.retrieve(
                    query=query,
                    top_k=settings.rag_top_k,
                    metadata_filters={k: v for k, v in metadata_filters.items() if v},
                    similarity_threshold=settings.rag_similarity_threshold,
                )
                for chunk in retrieved:
                    if chunk["id"] not in seen_ids:
                        seen_ids.add(chunk["id"])
                        new_chunks.append(chunk)

            all_chunks.extend(new_chunks)

            eval_result = await self.relevance_evaluator.evaluate(
                chunks=all_chunks,
                fault_description=fault_summary,
                severity=severity,
                cluster=cluster,
            )

            scores = eval_result.get("scores", [])
            # Filter to only relevant chunks
            all_chunks = [
                c for c, s in zip(all_chunks, scores + [0.5] * max(0, len(all_chunks) - len(scores)))
                if s >= settings.rag_similarity_threshold
            ]

            if eval_result.get("sufficient", False):
                logger.info("rag_agent.sufficient", incident_id=incident_id,
                           hop=hop, chunks=len(all_chunks))
                break

            missing = eval_result.get("missing_context", "")
            if missing and hop < settings.rag_max_retrieval_hops:
                current_queries = await self.query_reformer.reformulate(
                    original_query=queries["primary_query"],
                    missing_context=missing,
                    fault_description=fault_summary,
                )

        all_chunks.sort(key=lambda x: x.get("similarity_score", 0), reverse=True)
        final_chunks = all_chunks[:8]

        logger.info("rag_agent.complete",
                   incident_id=incident_id, chunks=len(final_chunks))

        return {**state, "rag_context": final_chunks}

    @staticmethod
    def _summarise_evidence(anomalies: list[dict], parsed_events: list[dict]) -> str:
        """Turn observed evidence into a short natural-language fault description."""
        parts: list[str] = []
        for anomaly in anomalies[:4]:
            description = str(anomaly.get("description") or "").strip()
            if description:
                parts.append(description)
        for event in parsed_events[:4]:
            event_type = str(event.get("event_type") or "").strip()
            if event_type:
                parts.append(f"event {event_type}")
        if not parts:
            return "unclassified Kubernetes workload degradation"
        return "; ".join(dict.fromkeys(parts))

    async def _gen_queries(self, fault_summary: str, severity: str,
                            cluster: str, anomalies: list[dict]) -> dict:
        ctx = {
            "observed_fault": fault_summary,
            "severity": severity,
            "cluster": cluster,
            "top_anomalies": [a.get("description", "") for a in anomalies[:3]],
        }
        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=QUERY_GEN_PROMPT),
                HumanMessage(content=json.dumps(ctx, indent=2)),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            parsed = json.loads(content)
            if not parsed.get("primary_query"):
                raise ValueError("LLM response is missing primary_query")
            return parsed
        except Exception as e:
            logger.error("rag_agent.query_gen_failed", error=str(e))
            return {
                "primary_query": f"Kubernetes diagnosis and remediation: {fault_summary}",
                "secondary_queries": [f"kubectl investigation steps for {fault_summary}"],
                "metadata_filters": {"severity_level": None},
            }
