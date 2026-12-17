"""
Short-Term Memory — PostgreSQL-backed ephemeral state store.

Stores per-session state with TTL-based expiry.
Used by the Orchestrator to track active incident workflow state.

Schema: short_term_memory (session_id, state_key, state_value JSONB, expires_at)
"""
from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta

import structlog
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from config.settings import settings

logger = structlog.get_logger(__name__)


class ShortTermMemory:
    """PostgreSQL-backed short-term memory with automatic TTL expiry."""

    def __init__(self):
        self.engine = create_engine(settings.database_url)
        self.ttl = settings.short_term_ttl_seconds

    async def store(self, session_id: str, state_key: str, state_value: dict) -> bool:
        """Store a state entry with TTL expiry."""
        expires = datetime.now(timezone.utc) + timedelta(seconds=self.ttl)
        try:
            with self.engine.connect() as conn:
                conn.execute(
                    text("""
                        INSERT INTO short_term_memory
                            (session_id, state_key, state_value, expires_at)
                        VALUES
                            (:session_id, :key, CAST(:value AS jsonb), :expires)
                    """),
                    {
                        "session_id": session_id,
                        "key": state_key,
                        "value": json.dumps(state_value, default=str),
                        "expires": expires,
                    }
                )
                conn.commit()
            return True
        except SQLAlchemyError as e:
            logger.error("stm.store_failed", error=str(e), session_id=session_id)
            return False

    async def retrieve(self, session_id: str, state_key: str) -> dict | None:
        """Retrieve non-expired state entry."""
        try:
            with self.engine.connect() as conn:
                row = conn.execute(
                    text("""
                        SELECT state_value FROM short_term_memory
                        WHERE session_id = :sid AND state_key = :key AND expires_at > NOW()
                        ORDER BY created_at DESC LIMIT 1
                    """),
                    {"sid": session_id, "key": state_key}
                ).fetchone()

            if row:
                v = row[0]
                return v if isinstance(v, dict) else json.loads(v)
            return None
        except SQLAlchemyError as e:
            logger.error("stm.retrieve_failed", error=str(e))
            return None

    async def get_session_state(self, session_id: str) -> dict:
        """Retrieve all non-expired state keys for a session."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(
                    text("""
                        SELECT state_key, state_value FROM short_term_memory
                        WHERE session_id = :sid AND expires_at > NOW()
                        ORDER BY created_at DESC
                    """),
                    {"sid": session_id}
                ).fetchall()

            result = {}
            for row in rows:
                v = row[1]
                result[row[0]] = v if isinstance(v, dict) else json.loads(v)
            return result
        except SQLAlchemyError as e:
            logger.error("stm.session_state_failed", error=str(e))
            return {}

    async def cleanup_expired(self) -> int:
        """Remove expired entries. Call periodically."""
        try:
            with self.engine.connect() as conn:
                result = conn.execute(
                    text("DELETE FROM short_term_memory WHERE expires_at < NOW()")
                )
                conn.commit()
                return result.rowcount
        except SQLAlchemyError as e:
            logger.error("stm.cleanup_failed", error=str(e))
            return 0
