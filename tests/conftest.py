"""
Shared pytest configuration.

Tests must never call a paid or rate-limited LLM/embedding API. Every test
session therefore defaults to the deterministic mock providers. Individual
tests may still override the provider explicitly.
"""
from __future__ import annotations

import os

# Must run before any test module imports ``config.settings``, which builds the
# Settings object at import time.
os.environ.setdefault("LLM_PROVIDER", "mock")
os.environ.setdefault("EMBEDDING_PROVIDER", "mock")
os.environ.setdefault("LANGCHAIN_TRACING_V2", "false")
