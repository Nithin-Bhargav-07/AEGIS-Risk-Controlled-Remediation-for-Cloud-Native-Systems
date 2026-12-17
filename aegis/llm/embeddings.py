"""
Provider-neutral embedding factory.

RAG and long-term memory are provider-neutral. The default is a local
sentence-transformer model (``BAAI/bge-small-en-v1.5``, 384 dimensions) which
is small enough to run alongside the testbed on an 8 GB machine.

Supported providers:

* ``local``  — FastEmbed / ONNX, no API key, deterministic, offline
* ``gemini`` — Google Gemini embeddings, same key as the chat model
* ``mock``   — deterministic hash embeddings for tests and CI
"""
from __future__ import annotations

import hashlib
import math
from typing import Any

from langchain_core.embeddings import Embeddings


class MockEmbeddings(Embeddings):
    """
    Deterministic hash-based embeddings for tests.

    The vectors are unit-normalised, so cosine similarity behaves like a real
    embedding space. They carry no semantic meaning; use them only to exercise
    plumbing.
    """

    def __init__(self, dimensions: int = 384):
        if dimensions <= 0:
            raise ValueError("dimensions must be positive")
        self.dimensions = dimensions

    def _embed(self, text: str) -> list[float]:
        seed = hashlib.sha256(text.encode("utf-8")).digest()
        values: list[float] = []
        counter = 0
        while len(values) < self.dimensions:
            block = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            for offset in range(0, len(block), 4):
                if len(values) >= self.dimensions:
                    break
                integer = int.from_bytes(block[offset : offset + 4], "big")
                values.append((integer / 2**32) * 2.0 - 1.0)
            counter += 1

        norm = math.sqrt(sum(value * value for value in values)) or 1.0
        return [value / norm for value in values]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)


class LocalFastEmbedEmbeddings(Embeddings):
    """
    Local embeddings through FastEmbed (ONNX), no API key required.

    The default model is ``BAAI/bge-small-en-v1.5`` (384 dimensions, ~130 MB),
    which runs comfortably on a laptop CPU. The model is downloaded on first
    use and cached by FastEmbed.
    """

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5"):
        self.model_name = model_name
        self._model: Any = None

    @property
    def model(self) -> Any:
        """Lazily construct the model so importing this module stays cheap."""
        if self._model is None:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self.model_name)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self.model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return next(self.model.query_embed(text)).tolist()

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return self.embed_query(text)


def build_embeddings(
    *,
    provider: str | None = None,
    model: str | None = None,
    dimensions: int | None = None,
) -> Any:
    """
    Build an embedding model for the configured provider.

    Args:
        provider: Override ``settings.embedding_provider``.
        model: Override the provider's configured model name.
        dimensions: Only used by the mock provider.

    Raises:
        RuntimeError: The selected provider has no API key configured.
        ValueError: The provider name is unknown.
    """
    if provider is None:
        from config.settings import settings

        provider = settings.embedding_provider

    selected = provider.strip().lower()
    known = {"local", "gemini", "mock"}
    if selected not in known:
        raise ValueError(
            f"Unknown embedding provider {selected!r}. Expected one of: "
            + ", ".join(sorted(known))
            + "."
        )

    if selected == "mock":
        return MockEmbeddings(dimensions=dimensions or 384)

    from config.settings import settings

    if selected == "local":
        return LocalFastEmbedEmbeddings(model_name=model or settings.local_embedding_model)

    if selected == "gemini":
        if not settings.gemini_api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Add it to .env or set EMBEDDING_PROVIDER=mock."
            )
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        return GoogleGenerativeAIEmbeddings(
            model=model or settings.gemini_embedding_model,
            google_api_key=settings.gemini_api_key,
        )

    # The provider name was validated above, so this is unreachable.
    raise AssertionError(f"unhandled embedding provider: {selected}")
