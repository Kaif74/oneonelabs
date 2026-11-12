"""Embedding providers with persisted model identity.

The local provider runs the pinned multilingual-e5-base ONNX artifact on CPU.
Endpoint providers remain supported, and an unconfigured deployment is
lexical-only. Every vector-producing configuration has an immutable identity
so an index cannot be queried with an incompatible model or artifact.
"""

from __future__ import annotations

import hashlib
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from app.core.config import get_settings

EmbeddingKind = Literal["query", "passage"]

# Pinned upstream model and the Transformers.js ONNX conversion used on CPU.
LOCAL_MODEL_ID = "intfloat/multilingual-e5-base"
LOCAL_MODEL_REVISION = "d128750597153bb5987e10b1c3493a34e5a4502a"
LOCAL_ARTIFACT_ID = "Xenova/multilingual-e5-base"
LOCAL_ARTIFACT_REVISION = "1ec9243030a27d1a115d5c340572074c125b58b2"
LOCAL_ARTIFACT_SHA256 = "df7a9a29309e3ad491e1783adf8baee710262cc06079c7cbab63c630277fac94"
LOCAL_TOKENIZER_SHA256 = "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"
LOCAL_QUERY_PREFIX = "query"
LOCAL_PASSAGE_PREFIX = "passage"


class EmbeddingUnavailableError(RuntimeError):
    """No embedding provider is configured or its artifact is missing."""


class EmbeddingProviderError(RuntimeError):
    """The configured embedding provider failed."""


class EmbeddingDimensionMismatchError(EmbeddingProviderError):
    """The configured or returned vector width does not match the index."""


class EmbeddingModelMismatchError(EmbeddingDimensionMismatchError):
    """The query model does not match the model that produced an index."""


@dataclass(frozen=True)
class EmbeddingIdentity:
    """Everything that determines whether two vectors are comparable."""

    provider: str
    model: str
    revision: str
    dimensions: int
    endpoint: str = ""
    artifact: str = ""
    artifact_revision: str = ""
    artifact_sha256: str = ""
    query_prefix: str = ""
    passage_prefix: str = ""
    normalize: bool = True
    pooling: str = "mean"

    @property
    def has_vectors(self) -> bool:
        return self.provider in {"local", "endpoint"}

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "revision": self.revision,
            "dimensions": self.dimensions,
            "endpoint": self.endpoint,
            "artifact": self.artifact,
            "artifact_revision": self.artifact_revision,
            "artifact_sha256": self.artifact_sha256,
            "query_prefix": self.query_prefix,
            "passage_prefix": self.passage_prefix,
            "normalize": self.normalize,
            "pooling": self.pooling,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> EmbeddingIdentity | None:
        if not value:
            return None
        return cls(
            provider=str(value.get("provider") or ""),
            model=str(value.get("model") or ""),
            revision=str(value.get("revision") or ""),
            dimensions=int(value.get("dimensions") or 0),
            endpoint=str(value.get("endpoint") or ""),
            artifact=str(value.get("artifact") or ""),
            artifact_revision=str(value.get("artifact_revision") or ""),
            artifact_sha256=str(value.get("artifact_sha256") or ""),
            query_prefix=str(value.get("query_prefix") or ""),
            passage_prefix=str(value.get("passage_prefix") or ""),
            normalize=bool(value.get("normalize", True)),
            pooling=str(value.get("pooling") or "mean"),
        )

    def compatibility_key(self) -> tuple[Any, ...]:
        return (
            self.provider,
            self.model,
            self.revision,
            self.dimensions,
            self.endpoint.rstrip("/"),
            self.artifact_sha256,
            self.query_prefix,
            self.passage_prefix,
            self.normalize,
            self.pooling,
        )

    def describe(self) -> str:
        detail = self.model or self.provider
        if self.revision:
            detail = f"{detail}@{self.revision[:12]}"
        if self.artifact_sha256:
            detail = f"{detail} sha256:{self.artifact_sha256[:12]}"
        return f"{self.provider}:{detail}:{self.dimensions}d"

    def require_compatible(self, other: EmbeddingIdentity, *, context: str = "index") -> None:
        if self.compatibility_key() == other.compatibility_key():
            return
        raise EmbeddingModelMismatchError(
            f"Embedding model mismatch for {context}: "
            f"index={self.describe()} configured={other.describe()}. "
            "Rebuild the index with the configured model or restore the pinned model."
        )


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


def _local_identity() -> EmbeddingIdentity:
    settings = get_settings()
    return EmbeddingIdentity(
        provider="local",
        model=settings.embedding_model or LOCAL_MODEL_ID,
        revision=settings.embedding_model_revision or LOCAL_MODEL_REVISION,
        dimensions=settings.embedding_dimensions,
        artifact=settings.embedding_artifact or LOCAL_ARTIFACT_ID,
        artifact_revision=settings.embedding_artifact_revision or LOCAL_ARTIFACT_REVISION,
        artifact_sha256=settings.embedding_artifact_sha256 or LOCAL_ARTIFACT_SHA256,
        query_prefix=settings.embedding_query_prefix or LOCAL_QUERY_PREFIX,
        passage_prefix=settings.embedding_passage_prefix or LOCAL_PASSAGE_PREFIX,
        normalize=True,
        pooling="mean",
    )


def _endpoint_identity() -> EmbeddingIdentity:
    settings = get_settings()
    return EmbeddingIdentity(
        provider="endpoint",
        model=settings.embedding_model,
        revision=settings.embedding_model_revision,
        dimensions=settings.embedding_dimensions,
        endpoint=settings.embedding_base_url.rstrip("/"),
        query_prefix=settings.embedding_query_prefix,
        passage_prefix=settings.embedding_passage_prefix,
        normalize=True,
        pooling="provider",
    )


def lexical_identity() -> EmbeddingIdentity:
    settings = get_settings()
    return EmbeddingIdentity(
        provider="lexical",
        model="lexical",
        revision="",
        dimensions=settings.embedding_dimensions,
        normalize=False,
        pooling="none",
    )


def _local_artifact_present() -> bool:
    settings = get_settings()
    configured = settings.embedding_local_model_path.strip()
    if not configured:
        return False
    path = Path(configured).expanduser()
    if path.is_dir():
        return (path / settings.embedding_local_model_file).is_file()
    return path.is_file()


def current_embedding_identity() -> EmbeddingIdentity:
    """Return the configured provider identity, or a lexical identity."""

    settings = get_settings()
    provider = settings.embedding_provider.strip().lower()
    if provider == "local":
        return _local_identity()
    if provider == "endpoint":
        return _endpoint_identity()
    if provider == "lexical":
        return lexical_identity()
    if _local_artifact_present():
        return _local_identity()
    if settings.embedding_base_url and settings.embedding_model:
        return _endpoint_identity()
    return lexical_identity()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class _LocalE5Runtime:
    """Loaded ONNX tokenizer/session. Initialization is lazy and serialized."""

    def __init__(self, identity: EmbeddingIdentity) -> None:
        settings = get_settings()
        configured = Path(settings.embedding_local_model_path).expanduser()
        if configured.is_dir():
            model_path = configured / settings.embedding_local_model_file
            tokenizer_path = configured / settings.embedding_local_tokenizer_file
        else:
            model_path = configured
            tokenizer_path = configured.parent / settings.embedding_local_tokenizer_file
        if not model_path.is_file():
            raise EmbeddingUnavailableError(
                f"Local embedding model artifact not found: {model_path}. "
                "Provision the pinned model cache or set ONEONE_EMBEDDING_LOCAL_MODEL_PATH."
            )
        if not tokenizer_path.is_file():
            raise EmbeddingUnavailableError(
                f"Local embedding tokenizer not found: {tokenizer_path}. "
                "Provision the pinned tokenizer.json next to the model artifact."
            )
        self.identity = identity
        self.model_path = model_path
        self.tokenizer_path = tokenizer_path
        self.batch_size = settings.embedding_batch_size
        self.max_tokens = settings.embedding_max_tokens
        self.timeout_seconds = settings.embedding_local_timeout_seconds
        self._lock = threading.Lock()

        if settings.embedding_verify_artifacts:
            expected_model = identity.artifact_sha256
            if expected_model:
                actual_model = _sha256(model_path)
                if actual_model != expected_model:
                    raise EmbeddingProviderError(
                        "Local embedding artifact checksum mismatch: "
                        f"expected {expected_model}, received {actual_model}"
                    )
            expected_tokenizer = (
                settings.embedding_tokenizer_sha256 or LOCAL_TOKENIZER_SHA256
            )
            if expected_tokenizer:
                actual_tokenizer = _sha256(tokenizer_path)
                if actual_tokenizer != expected_tokenizer:
                    raise EmbeddingProviderError(
                        "Local embedding tokenizer checksum mismatch: "
                        f"expected {expected_tokenizer}, received {actual_tokenizer}"
                    )

        try:
            from tokenizers import Tokenizer

            tokenizer = Tokenizer.from_file(str(tokenizer_path))
            tokenizer.enable_truncation(max_length=self.max_tokens)
            tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
            import onnxruntime as ort

            options = ort.SessionOptions()
            threads = settings.embedding_threads or min(4, max(1, os.cpu_count() or 4))
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            session = ort.InferenceSession(
                str(model_path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:  # noqa: BLE001 - import/runtime failures are provider errors
            raise EmbeddingProviderError(
                f"Local embedding model could not be loaded: {exc}"
            ) from exc

        self.tokenizer = tokenizer
        self.session = session
        self._input_names = {item.name for item in session.get_inputs()}

    def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        if not texts:
            return []
        prefix = (
            self.identity.query_prefix if kind == "query" else self.identity.passage_prefix
        )
        prepared = [_prefix(text, prefix) for text in texts]
        deadline = time.monotonic() + self.timeout_seconds
        vectors: list[list[float]] = []
        with self._lock:
            for start in range(0, len(prepared), self.batch_size):
                if time.monotonic() > deadline:
                    raise EmbeddingProviderError(
                        "Local embedding timed out after "
                        f"{self.timeout_seconds:.1f}s; reduce batch size or document length"
                    )
                batch = prepared[start : start + self.batch_size]
                vectors.extend(self._embed_batch(batch))
        return vectors

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        encodings = self.tokenizer.encode_batch(texts)
        input_ids = np.asarray([item.ids for item in encodings], dtype=np.int64)
        attention_mask = np.asarray(
            [item.attention_mask for item in encodings], dtype=np.int64
        )
        feeds: dict[str, Any] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)
        try:
            output = self.session.run(None, feeds)[0]
        except Exception as exc:  # noqa: BLE001 - ONNX failures are provider errors
            raise EmbeddingProviderError(f"Local embedding inference failed: {exc}") from exc

        mask = attention_mask[..., None].astype(np.float32)
        summed = (output * mask).sum(axis=1)
        counts = np.clip(mask.sum(axis=1), 1e-9, None)
        pooled = summed / counts
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        normalized = pooled / np.clip(norms, 1e-12, None)
        return [
            _fit([float(value) for value in row], self.identity.dimensions)
            for row in normalized
        ]


def _prefix(text: str, prefix: str) -> str:
    if not prefix:
        return text
    marker = f"{prefix}:"
    if text.lstrip().lower().startswith(marker):
        return text
    return f"{prefix}: {text}"


_runtime_lock = threading.Lock()
_runtimes: dict[tuple[Any, ...], _LocalE5Runtime] = {}


def _local_runtime(identity: EmbeddingIdentity) -> _LocalE5Runtime:
    settings = get_settings()
    key = (
        str(Path(settings.embedding_local_model_path).expanduser()),
        settings.embedding_local_model_file,
        settings.embedding_local_tokenizer_file,
        identity.compatibility_key(),
    )
    with _runtime_lock:
        runtime = _runtimes.get(key)
        if runtime is None:
            runtime = _LocalE5Runtime(identity)
            _runtimes[key] = runtime
        return runtime


def clear_embedding_cache() -> None:
    """Drop loaded model runtimes (tests and controlled reloads)."""

    with _runtime_lock:
        _runtimes.clear()


def warm_embedding_model() -> bool:
    """Load the local model before a request or voice turn needs it."""

    identity = current_embedding_identity()
    if identity.provider != "local":
        return False
    _local_runtime(identity)
    return True


def _endpoint_embed(
    texts: list[str], *, identity: EmbeddingIdentity, kind: EmbeddingKind
) -> list[list[float]]:
    settings = get_settings()
    if not settings.embedding_base_url or not settings.embedding_model:
        raise EmbeddingUnavailableError(
            "No endpoint embedding provider is configured. Set "
            "ONEONE_EMBEDDING_BASE_URL and ONEONE_EMBEDDING_MODEL."
        )
    prefix = identity.query_prefix if kind == "query" else identity.passage_prefix
    inputs = [_prefix(text, prefix) for text in texts]
    url = f"{settings.embedding_base_url.rstrip('/')}/embeddings"
    headers = {"Content-Type": "application/json"}
    if settings.embedding_api_key:
        headers["Authorization"] = f"Bearer {settings.embedding_api_key}"
    payload = {
        "input": inputs,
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


def embed_texts(
    texts: list[str],
    *,
    kind: EmbeddingKind = "passage",
    identity: EmbeddingIdentity | None = None,
) -> list[list[float]]:
    """Embed texts with the configured or pinned provider.

    ``kind`` selects the E5 query/passage prefix. Endpoint deployments keep
    their existing raw-input behavior unless prefixes are explicitly configured.
    """

    if not texts:
        return []
    configured = current_embedding_identity()
    if identity is not None:
        identity.require_compatible(configured)
        active = identity
    else:
        active = configured
    if active.provider == "lexical":
        raise EmbeddingUnavailableError(
            "No embedding provider is configured. Set a local model path or "
            "ONEONE_EMBEDDING_BASE_URL and ONEONE_EMBEDDING_MODEL."
        )
    if active.provider == "local":
        return _local_runtime(active).embed(texts, kind)
    if active.provider == "endpoint":
        return _endpoint_embed(texts, identity=active, kind=kind)
    raise EmbeddingProviderError(f"Unsupported embedding provider: {active.provider}")


def embed_text(
    text: str,
    *,
    kind: EmbeddingKind = "query",
    identity: EmbeddingIdentity | None = None,
) -> list[float]:
    return embed_texts([text], kind=kind, identity=identity)[0]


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
