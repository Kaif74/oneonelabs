"""Embedding client for semantic retrieval.

There is deliberately no offline/hashed fallback: retrieval is lexical-only
until ``ONEONE_EMBEDDING_BASE_URL`` and ``ONEONE_EMBEDDING_MODEL`` are set.
"""

from __future__ import annotations

import math

import httpx

from app.core.config import get_settings


class EmbeddingUnavailableError(RuntimeError):
    """No embedding provider is configured."""


class EmbeddingProviderError(RuntimeError):
    """The configured embedding provider failed."""


class EmbeddingDimensionMismatchError(EmbeddingProviderError):
    """The configured or returned vector width does not match the index."""


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        return vector
    return [value / norm for value in vector]


def _fit(vector: list[float], dimensions: int) -> list[float]:
    if len(vector) == dimensions:
        return vector
    raise EmbeddingDimensionMismatchError(
        f"Embedding dimension mismatch: expected {dimensions}, received {len(vector)}"
    )


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    settings = get_settings()
    if not settings.embedding_configured:
        raise EmbeddingUnavailableError(
            "No embedding provider is configured. Set ONEONE_EMBEDDING_BASE_URL "
            "and ONEONE_EMBEDDING_MODEL."
        )
    url = f"{settings.embedding_base_url.rstrip('/')}/embeddings"
    headers = {"Content-Type": "application/json"}
    if settings.embedding_api_key:
        headers["Authorization"] = f"Bearer {settings.embedding_api_key}"
    payload = {
        "input": texts,
        "model": settings.embedding_model,
        "dimensions": settings.embedding_dimensions,
    }
    try:
        with httpx.Client(timeout=settings.embedding_timeout_seconds) as client:
            response = client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            body = response.json()
        rows = body.get("data", [])
        vectors = [
            _normalize(_fit(list(row["embedding"]), settings.embedding_dimensions))
            for row in rows
        ]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise EmbeddingProviderError(f"Embedding provider request failed: {exc}") from exc
    if len(vectors) != len(texts):
        raise EmbeddingProviderError("Embedding provider returned an unexpected vector count")
    return vectors


def embed_text(text: str) -> list[float]:
    return embed_texts([text])[0]


def cosine_similarity(first: list[float], second: list[float]) -> float:
    if not first or not second:
        return 0.0
    if len(first) != len(second):
        raise EmbeddingDimensionMismatchError(
            "Embedding dimension mismatch during retrieval"
        )
    length = len(first)
    dot = sum(first[index] * second[index] for index in range(length))
    first_norm = math.sqrt(sum(value * value for value in first[:length]))
    second_norm = math.sqrt(sum(value * value for value in second[:length]))
    if first_norm <= 0 or second_norm <= 0:
        return 0.0
    return dot / (first_norm * second_norm)
