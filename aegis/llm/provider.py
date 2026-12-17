"""
Provider-neutral chat-model factory.

The agents should not import a vendor SDK directly. They call
``build_chat_model()`` and receive a LangChain-compatible chat model. This keeps
the Gemini/Groq choice in configuration and lets tests run against a
deterministic mock without network access.

Supported providers:

* ``gemini`` — Google Gemini via ``langchain-google-genai`` (recommended primary)
* ``groq``   — Groq via ``langchain-groq`` (fast fallback)
* ``ollama`` — local Ollama models through the OpenAI-compatible endpoint
* ``openai_compatible`` — vLLM, LM Studio, llama.cpp, OpenRouter, Together, etc.
* ``mock``   — deterministic local model for tests and CI
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage

DEFAULT_MOCK_RESPONSE = json.dumps(
    {
        "root_cause": "mock provider: no model call was made",
        "immediate_actions": [
            {
                "action": "kubectl describe pod <pod> -n <namespace>",
                "priority": 1,
                "rationale": "collect evidence before acting",
                "risk_level": "LOW",
                "estimated_resolution_time_minutes": 5,
                "requires_human_approval": False,
            }
        ],
        "escalation_required": True,
        "escalation_reason": "mock provider cannot diagnose",
        "tools_to_execute": ["incident_ticket"],
        "confidence": 0.0,
        "safety_check_passed": True,
    }
)


class MockChatModel:
    """
    Minimal LangChain-compatible chat model for tests.

    It implements the two methods the agents use: ``bind_tools`` and
    ``ainvoke``/``invoke``. It always returns the same ``AIMessage``, so the
    ReAct loop terminates immediately and the decision parser receives valid
    JSON.
    """

    def __init__(self, response: str = DEFAULT_MOCK_RESPONSE):
        self.response = response

    def bind_tools(self, tools: Any, **kwargs: Any) -> "MockChatModel":
        """Return self so ``llm.bind_tools(...).ainvoke(...)`` works."""
        return self

    def invoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        """Return the configured mock response."""
        return AIMessage(content=self.response)

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        """Async variant used by the agents."""
        return self.invoke(messages)


def build_chat_model(
    *,
    provider: str | None = None,
    model: str | None = None,
    temperature: float = 0.0,
) -> Any:
    """
    Build a chat model for the configured provider.

    Args:
        provider: Override ``settings.llm_provider``.
        model: Override the provider's configured model ID.
        temperature: Sampling temperature. Keep at 0 for diagnosis.

    Raises:
        RuntimeError: The selected provider has no API key configured.
        ValueError: The provider name is unknown.
    """
    if provider is None:
        from config.settings import settings

        provider = settings.llm_provider

    selected = provider.strip().lower()
    known = {"gemini", "groq", "ollama", "openai_compatible", "mock"}
    if selected not in known:
        raise ValueError(
            f"Unknown LLM provider {selected!r}. Expected one of: "
            + ", ".join(sorted(known))
            + "."
        )

    # Return early so tests can use the mock without loading application settings.
    if selected == "mock":
        return MockChatModel()

    from config.settings import settings

    if selected == "gemini":
        if not settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to .env or set LLM_PROVIDER=mock."
            )
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=model or settings.gemini_model,
            google_api_key=settings.gemini_api_key,
            temperature=temperature,
        )

    if selected == "groq":
        if not settings.groq_api_key:
            raise RuntimeError(
                "GROQ_API_KEY is not set. Add it to .env or set LLM_PROVIDER=mock."
            )
        from langchain_groq import ChatGroq

        return ChatGroq(
            model=model or settings.groq_model,
            api_key=settings.groq_api_key,
            temperature=temperature,
        )

    if selected in {"ollama", "openai_compatible"}:
        from langchain_openai import ChatOpenAI

        if selected == "ollama":
            base_url = settings.ollama_base_url.rstrip("/") + "/v1"
            api_key = "ollama"
            default_model = settings.ollama_model
        else:
            base_url = settings.openai_compatible_base_url
            api_key = settings.openai_compatible_api_key
            default_model = settings.openai_compatible_model

        return ChatOpenAI(
            model=model or default_model,
            base_url=base_url,
            api_key=api_key,
            temperature=temperature,
        )

    # The provider name was validated above, so this is unreachable.
    raise AssertionError(f"unhandled provider: {selected}")
