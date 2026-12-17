"""
Slack Alert Tool — posts incident alerts to Slack channels.

Input schema:
  channel: str       — Slack channel (e.g. #k8s-incidents)
  text: str          — fallback plain text
  blocks: list[dict] — Slack Block Kit blocks

Retry: 3 attempts with exponential backoff
"""
from __future__ import annotations

import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

from config.settings import settings

logger = structlog.get_logger(__name__)


class SlackTool:
    """Posts incident alerts to Slack via Bot Token API."""

    def __init__(self):
        self.bot_token = settings.slack_bot_token
        self.default_channel = settings.slack_alert_channel

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
    async def execute(self, payload: dict) -> dict:
        if not self.bot_token:
            logger.warning("slack_tool.skipped", reason="SLACK_BOT_TOKEN not configured")
            return {"status": "skipped", "reason": "SLACK_BOT_TOKEN not configured"}

        channel = payload.get("channel", self.default_channel)
        text = payload.get("text", "AEGIS Alert")
        blocks = payload.get("blocks")

        try:
            from slack_sdk.web.async_client import AsyncWebClient

            client = AsyncWebClient(token=self.bot_token)
            kwargs = {"channel": channel, "text": text}
            if blocks:
                kwargs["blocks"] = blocks

            response = await client.chat_postMessage(**kwargs)
            result = {"status": "sent", "channel": channel, "ts": response.get("ts")}
            logger.info("slack_tool.sent", channel=channel)
            return result

        except Exception as e:
            logger.error("slack_tool.failed", error=str(e))
            raise
