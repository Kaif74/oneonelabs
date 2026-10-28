import hashlib
import math
import re
from collections import Counter

import httpx

from app.core.config import get_settings
from app.models import EMBEDDING_DIMENSIONS

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9'-]*")


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0:
        return vector
    return [value / norm for value in vector]


def _fit(vector: list[float], dimensions: int) -> list[float]:
    if len(vector) == dimensions:
        return vector
    if len(vector) > dimensions:
        return vector[:dimensions]
    return vector + [0.0] * (dimensions - len(vector))


def hashed_embedding(text: str, dimensions: int = EMBEDDING_DIMENSIONS) -> list[float]:
    """Deterministic offline embedding using signed feature hashing.

    This keeps semantic search usable without a model download. Configure
    ``ONEONE_EMBEDDING_BASE_URL`` and ``ONEONE_EMBEDDING_MODEL`` for real
    embeddings; the vector column and pgvector index stay the same.
    """

    vector = [0.0] * dimensions
    tokens = _TOKEN_RE.findall(text.lower())
    features: Counter[str] = Counter(tokens)
    for first, second in zip(tokens, tokens[1:], strict=False):
        features[f"{first} {second}"] += 0.5

    for feature, weight in features.items():
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
        first_index = int.from_bytes(digest[:4], "little") % dimensions
        second_index = int.from_bytes(digest[4:8], "little") % dimensions
        sign = 1.0 if digest[8] % 2 == 0 else -1.0
        scaled = weight * (1.0 + math.log1p(weight))
        vector[first_index] += sign * scaled
        vector[second_index] += (sign * 0.5) * scaled
    return _normalize(vector)


def _remote_embeddings(texts: list[str]) -> list[list[float]] | None:
    settings = get_settings()
    if not settings.embedding_configured:
        return None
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
        if len(vectors) != len(texts):
            return None
        return vectors
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    remote = _remote_embeddings(texts)
    if remote is not None:
        return remote
    settings = get_settings()
    return [hashed_embedding(text, settings.embedding_dimensions) for text in texts]


def embed_text(text: str) -> list[float]:
    return embed_texts([text])[0]


def cosine_similarity(first: list[float], second: list[float]) -> float:
    if not first or not second:
        return 0.0
    length = min(len(first), len(second))
    dot = sum(first[index] * second[index] for index in range(length))
    first_norm = math.sqrt(sum(value * value for value in first[:length]))
    second_norm = math.sqrt(sum(value * value for value in second[:length]))
    if first_norm <= 0 or second_norm <= 0:
        return 0.0
    return dot / (first_norm * second_norm)
