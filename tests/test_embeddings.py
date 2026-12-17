"""Unit tests for the embedding provider factory and mock embeddings."""
from __future__ import annotations

import math

import pytest

from aegis.llm.embeddings import MockEmbeddings, build_embeddings


def test_mock_embeddings_are_deterministic() -> None:
    embeddings = MockEmbeddings(dimensions=32)

    first = embeddings.embed_query("CrashLoopBackOff on payment-prod")
    second = embeddings.embed_query("CrashLoopBackOff on payment-prod")

    assert first == second


def test_mock_embeddings_are_unit_normalised() -> None:
    embeddings = MockEmbeddings(dimensions=64)

    vector = embeddings.embed_query("OOMKilled with exit code 137")

    norm = math.sqrt(sum(value * value for value in vector))
    assert norm == pytest.approx(1.0)
    assert len(vector) == 64


def test_mock_embeddings_batch_returns_one_vector_per_text() -> None:
    embeddings = MockEmbeddings(dimensions=16)

    vectors = embeddings.embed_documents(["cpu stress", "memory stress", "dns failure"])

    assert len(vectors) == 3
    assert all(len(vector) == 16 for vector in vectors)


def test_different_texts_produce_different_vectors() -> None:
    embeddings = MockEmbeddings(dimensions=16)

    assert embeddings.embed_query("cpu") != embeddings.embed_query("memory")


def test_build_embeddings_mock_is_configurable() -> None:
    embeddings = build_embeddings(provider="mock", dimensions=128)

    assert isinstance(embeddings, MockEmbeddings)
    assert len(embeddings.embed_query("test")) == 128


def test_unknown_embedding_provider_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unknown embedding provider"):
        build_embeddings(provider="does-not-exist")


def test_mock_embeddings_reject_non_positive_dimensions() -> None:
    with pytest.raises(ValueError):
        MockEmbeddings(dimensions=0)


def test_local_embeddings_construct_without_downloading() -> None:
    embeddings = build_embeddings(provider="local")

    assert embeddings.model_name.endswith("bge-small-en-v1.5")
    # The ONNX model is loaded lazily on first embed, not at construction.
    assert embeddings._model is None
