"""
Relevance Evaluator — LLM-based assessment of RAG retrieval quality.
Determines whether retrieved chunks are sufficient or another retrieval hop is needed.
"""
from __future__ import annotations

import json

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from aegis.llm.provider import build_chat_model

from config.settings import settings

logger = structlog.get_logger(__name__)

EVAL_PROMPT = """Evaluate retrieved Kubernetes runbook chunks for relevance to a specific incident.

Score each chunk 0.0–1.0:
  1.0 — Directly addresses this fault with actionable kubectl/ops commands
  0.8 — Highly relevant, covers the incident type broadly
  0.6 — Somewhat relevant, partially applicable
  0.4 — Marginally relevant, tangential
  0.0 — Irrelevant to this incident

Return JSON:
{
  "scores": [0.0-1.0 per chunk in order],
  "sufficient": true/false,
  "missing_context": "what additional context would improve the response (empty string if sufficient)",
  "coverage_assessment": "which aspects of the incident are well-covered"
}
"""


class RelevanceEvaluator:
    """Evaluates RAG retrieval relevance using LLM judgment."""

    def __init__(self):
        self.llm = build_chat_model(temperature=0)

    async def evaluate(
        self,
        chunks: list[dict],
        fault_description: str,
        severity: str,
        cluster: str,
    ) -> dict:
        if not chunks:
            return {
                "scores": [], "sufficient": False,
                "missing_context": f"No chunks retrieved for {fault_description}",
                "coverage_assessment": "None",
            }

        summaries = [
            {"idx": i, "title": c.get("runbook_title", "?"),
             "incident_type_tag": c.get("incident_type", "?"),
             "content_preview": c.get("content", "")[:350]}
            for i, c in enumerate(chunks[:8])
        ]

        try:
            response = await self.llm.ainvoke([
                SystemMessage(content=EVAL_PROMPT),
                HumanMessage(content=(
                    f"Observed fault: {fault_description} | Severity: {severity} | Cluster: {cluster}\n\n"
                    f"Retrieved chunks:\n{json.dumps(summaries, indent=2)}"
                )),
            ])
            content = response.content.strip()
            if "```" in content:
                content = content.split("```")[1].lstrip("json").strip()
            result = json.loads(content)

            # Ensure scores array matches chunk count
            scores = result.get("scores", [])
            while len(scores) < len(chunks):
                scores.append(0.5)
            result["scores"] = scores[:len(chunks)]
            return result

        except Exception as e:
            logger.error("relevance_evaluator.failed", error=str(e))
            return {
                "scores": [0.7] * len(chunks),
                "sufficient": True,
                "missing_context": "",
                "coverage_assessment": "Evaluation unavailable — using retrieved chunks as-is",
            }
