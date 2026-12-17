"""
Live integration test for NotionMCPTool.

Option 2 — calls the tool directly without the full pipeline stack.
Requires NOTION_API_KEY and NOTION_INCIDENT_DATABASE_ID in .env to create a real page.
Without credentials the tool returns {"status": "skipped"} — the test passes either way.

Run:
    python -m pytest tests/test_notion_tool.py -v
    # or directly:
    python tests/test_notion_tool.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Allow running directly from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from tools.notion_tool import NotionMCPTool


SAMPLE_PAYLOAD_SEV1 = {
    "title": "CrashLoopBackOff — payment-prod",
    "incident_id": "INC-TEST-NOTION-001",
    "cluster": "payment-prod",
    "severity": "SEV-1",
    "root_cause": "Pod restarting due to missing CONFIG_URL environment variable. Exit code 1 on every start.",
    "actions": [
        {
            "priority": "IMMEDIATE",
            "action": "Check pod environment variables via kubectl describe pod",
            "risk_level": "LOW",
            "estimated_resolution_time_minutes": 5,
        },
        {
            "priority": "HIGH",
            "action": "Patch deployment to add missing CONFIG_URL env var",
            "risk_level": "MEDIUM",
            "estimated_resolution_time_minutes": 15,
        },
        {
            "priority": "HIGH",
            "action": "Restart pod after patch and verify it stays Running",
            "risk_level": "LOW",
            "estimated_resolution_time_minutes": 5,
        },
    ],
    "status": "open",
}

SAMPLE_PAYLOAD_SEV0 = {
    "title": "CascadingFailure — payment-prod",
    "incident_id": "INC-TEST-NOTION-002",
    "cluster": "payment-prod",
    "severity": "SEV-0",
    "root_cause": "Node memory exhaustion triggered cascading pod evictions across payment namespace.",
    "actions": [
        {
            "priority": "IMMEDIATE",
            "action": "Cordon and drain the affected node",
            "risk_level": "MEDIUM",
            "estimated_resolution_time_minutes": 10,
        },
        {
            "priority": "IMMEDIATE",
            "action": "Trigger cluster autoscaler to provision replacement node",
            "risk_level": "LOW",
            "estimated_resolution_time_minutes": 5,
        },
    ],
    "status": "open",
}

SAMPLE_PAYLOAD_SEV3 = {
    "title": "CPUThrottling — analytics-prod",
    "incident_id": "INC-TEST-NOTION-003",
    "cluster": "analytics-prod",
    "severity": "SEV-3",
    "root_cause": "CPU limits set too low for current workload. Throttling at 80% of the time.",
    "actions": [
        {
            "priority": "NORMAL",
            "action": "Increase CPU limit from 500m to 1000m",
            "risk_level": "LOW",
            "estimated_resolution_time_minutes": 10,
        },
    ],
    "status": "open",
}


class TestNotionToolLive:

    @pytest.mark.asyncio
    async def test_sev1_crashloop(self):
        """SEV-1 CrashLoopBackOff — creates page or skips gracefully if unconfigured."""
        tool = NotionMCPTool()
        result = await tool.execute(SAMPLE_PAYLOAD_SEV1)

        print(f"\n[SEV-1] Result: {result}")
        assert result["status"] in ("created", "skipped")

        if result["status"] == "created":
            assert "page_id" in result
            assert "url" in result
            print(f"  Page created: {result['url']}")

    @pytest.mark.asyncio
    async def test_sev0_cascading_failure(self):
        """SEV-0 CascadingFailure — highest severity, red emoji in title."""
        tool = NotionMCPTool()
        result = await tool.execute(SAMPLE_PAYLOAD_SEV0)

        print(f"\n[SEV-0] Result: {result}")
        assert result["status"] in ("created", "skipped")

        if result["status"] == "created":
            assert "page_id" in result
            print(f"  Page created: {result['url']}")

    @pytest.mark.asyncio
    async def test_sev3_cpu_throttling(self):
        """SEV-3 CPUThrottling — lower severity, blue emoji in title."""
        tool = NotionMCPTool()
        result = await tool.execute(SAMPLE_PAYLOAD_SEV3)

        print(f"\n[SEV-3] Result: {result}")
        assert result["status"] in ("created", "skipped")

    @pytest.mark.asyncio
    async def test_skips_gracefully_without_credentials(self):
        """Tool must return skipped (not raise) when credentials are absent."""
        tool = NotionMCPTool()
        tool.api_key = None
        tool.database_id = None

        result = await tool.execute(SAMPLE_PAYLOAD_SEV1)

        assert result["status"] == "skipped"
        assert "reason" in result
        print(f"\n[no creds] Result: {result}")

    @pytest.mark.asyncio
    async def test_empty_actions_list(self):
        """Tool must not crash when actions list is empty."""
        tool = NotionMCPTool()
        payload = {**SAMPLE_PAYLOAD_SEV1, "actions": [], "incident_id": "INC-TEST-NOTION-004"}
        result = await tool.execute(payload)

        assert result["status"] in ("created", "skipped")
        print(f"\n[empty actions] Result: {result}")

    @pytest.mark.asyncio
    async def test_all_severity_emojis(self):
        """Each severity level maps to the correct emoji in the page title."""
        from tools.notion_tool import SEV_EMOJI

        assert SEV_EMOJI["SEV-0"] == "🔴"
        assert SEV_EMOJI["SEV-1"] == "🟠"
        assert SEV_EMOJI["SEV-2"] == "🟡"
        assert SEV_EMOJI["SEV-3"] == "🔵"
        assert SEV_EMOJI["SEV-4"] == "🟢"


# Allow direct execution without pytest
if __name__ == "__main__":
    async def run():
        print("=== NotionMCPTool Live Test ===\n")
        tool = NotionMCPTool()

        for label, payload in [
            ("SEV-1 CrashLoopBackOff", SAMPLE_PAYLOAD_SEV1),
            ("SEV-0 CascadingFailure",  SAMPLE_PAYLOAD_SEV0),
            ("SEV-3 CPUThrottling",     SAMPLE_PAYLOAD_SEV3),
        ]:
            print(f"Testing: {label}")
            result = await tool.execute(payload)
            print(f"  → {result}\n")

    asyncio.run(run())
