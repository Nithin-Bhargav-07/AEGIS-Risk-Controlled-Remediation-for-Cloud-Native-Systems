"""
Incident Ticket Tool — persists and updates incident records in PostgreSQL.

Input schema:
  incident_id: str
  cluster: str
  severity: str
  root_cause: str
  actions: list[dict]
  decision: dict

Retry: 3 attempts with exponential backoff
"""
from __future__ import annotations

import json

import structlog
from sqlalchemy import create_engine, text
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import settings

logger = structlog.get_logger(__name__)


class IncidentTicketTool:
    """Persists incident resolution data to PostgreSQL incidents table."""

    def __init__(self):
        self.engine = create_engine(settings.database_url)

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=5))
    async def execute(self, payload: dict) -> dict:
        incident_id = payload.get("incident_id")
        cluster = payload.get("cluster", "unknown")
        severity = payload.get("severity", "SEV-3")
        root_cause = payload.get("root_cause", "Under investigation")
        actions = payload.get("actions", [])
        decision = payload.get("decision", {})

        try:
            with self.engine.connect() as conn:
                conn.execute(
                    text("""
                        UPDATE incidents
                        SET
                            severity = :severity,
                            root_cause = :root_cause,
                            remediation_taken = CAST(:remediation AS jsonb),
                            agent_reasoning = :reasoning,
                            status = 'active',
                            updated_at = NOW()
                        WHERE incident_id = :incident_id
                    """),
                    {
                        "incident_id": incident_id,
                        "severity": severity,
                        "root_cause": root_cause,
                        "remediation": json.dumps(actions),
                        "reasoning": json.dumps(decision, default=str),
                    }
                )
                conn.commit()

            result = {"status": "updated", "incident_id": incident_id}
            logger.info("incident_ticket.updated", incident_id=incident_id)
            return result

        except Exception as e:
            logger.error("incident_ticket.failed", error=str(e))
            raise
