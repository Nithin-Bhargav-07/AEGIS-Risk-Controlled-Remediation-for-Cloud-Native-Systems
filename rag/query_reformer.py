"""
Query Reformer — generates improved queries for multi-hop RAG retrieval.
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings

logger = structlog.get_logger(__name__)

REFORMER_PROMPT = """You are a RAG query optimization specialist for Kubernetes SRE operations.

The previous retrieval was insufficient. Generate 3 improved, more specific queries.

Return JSON: {"queries": ["query1", "query2", "query3"]}

Requirements:
- Each query should target a different aspect of the missing context
- Use precise Kubernetes/SRE terminology
- Include specific resource types (Pod, Node, Deployment, etc.) when relevant
- Make queries operational — focus on diagnosis and remediation steps
"""


class QueryReformer:
    """Reformulates retrieval queries for multi-hop Agentic RAG."""

    def __init__(self):
        self.llm = build_chat_model(temperature=0.3)

    async def reformulate(
        self, original_query: str, missing_context: str, fault_description: str
    ) -> list[str]:
        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=REFORMER_PROMPT),
                HumanMessage(content=(
                    f"Original query: {original_query}\n"
                    f"Observed fault: {fault_description}\n"
                    f"Missing context: {missing_context}\n"
                    "Generate 3 improved queries."
                )),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            return json.loads(content).get("queries", [original_query])
        except Exception as e:
            logger.error("query_reformer.failed", error=str(e))
            return [
                f"{fault_description} Kubernetes diagnosis commands",
                f"{fault_description} remediation steps runbook",
                original_query,
            ]
