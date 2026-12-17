"""Unit tests for the provider-neutral chat-model factory."""
from __future__ import annotations

import asyncio
import json

import pytest
from langchain_core.messages import AIMessage

from aegis.llm.provider import (
    DEFAULT_MOCK_RESPONSE,
    MockChatModel,
    build_chat_model,
)


def test_mock_provider_returns_aimessage() -> None:
    model = build_chat_model(provider="mock")

    message = model.invoke([])

    assert isinstance(message, AIMessage)
    assert message.content == DEFAULT_MOCK_RESPONSE


def test_mock_provider_supports_async_and_tool_binding() -> None:
    model = build_chat_model(provider="mock").bind_tools([object()])

    message = asyncio.run(model.ainvoke([]))

    assert isinstance(message, AIMessage)
    assert message.content == DEFAULT_MOCK_RESPONSE


def test_mock_response_is_valid_decision_json() -> None:
    payload = json.loads(DEFAULT_MOCK_RESPONSE)

    assert "root_cause" in payload
    assert "immediate_actions" in payload
    assert payload["confidence"] == 0.0
    assert payload["escalation_required"] is True


def test_unknown_provider_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown LLM provider"):
        build_chat_model(provider="does-not-exist")


def test_custom_mock_response_is_returned() -> None:
    model = MockChatModel(response='{"ok": true}')

    assert model.invoke([]).content == '{"ok": true}'


def test_ollama_uses_local_openai_compatible_endpoint() -> None:
    model = build_chat_model(provider="ollama")

    assert model.model_name  # configured model, not a hard-coded default
    assert "11434" in model.openai_api_base


def test_openai_compatible_points_at_configured_base_url() -> None:
    model = build_chat_model(provider="openai_compatible")

    assert model.model_name
    assert model.openai_api_base
