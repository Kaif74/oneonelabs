import logging
import math
import re
import time
from collections import Counter
from dataclasses import dataclass

from sqlmodel import Session, select

from app.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingIdentity,
    EmbeddingProviderError,
    cosine_similarity,
    current_embedding_identity,
    embed_text,
    embed_texts,
    lexical_identity,
)
from app.execution_config import current_config
from app.models import (
    EMBEDDING_DIMENSIONS,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexVersion,
    utcnow,
)
from app.schemas import KnowledgeSearchHit, KnowledgeSearchResponse

logger = logging.getLogger("oneone.knowledge")


class NoIndexableTextError(ValueError):
    """The source produced no searchable chunks."""


@dataclass(frozen=True)
class IndexBuild:
    text: str
    pieces: list[str]
    vectors: list[list[float] | None]
    tokens: list[int]
    identity: EmbeddingIdentity | None = None

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens)

CHUNK_TARGET_CHARS = 900
CHUNK_OVERLAP_CHARS = 120
_TARGET_CHARS = CHUNK_TARGET_CHARS
_OVERLAP_CHARS = CHUNK_OVERLAP_CHARS
_TOKEN_RE = re.compile(r"[^\W_][\w'\u0900-\u097f-]*", re.UNICODE)

_STOPWORDS = {
    "a",
    "about",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "do",
    "for",
    "from",
    "has",
    "have",
    "how",
    "i",
    "if",
    "in",
    "is",
    "it",
    "its",
    "of",
    "on",
    "or",
    "our",
    "that",
    "the",
    "their",
    "this",
    "to",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "will",
    "with",
    "you",
    "your",
}


def estimate_tokens(text: str) -> int:
    words = len(text.split())
    return max(1, round(words * 1.33))


def _split_long(paragraph: str, target: int, overlap: int) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", paragraph)
    pieces: list[str] = []
    current = ""

    for sentence in sentences:
        if len(sentence) > target:
            if current:
                pieces.append(current)
                current = ""
            start = 0
            while start < len(sentence):
                end = min(start + target, len(sentence))
                pieces.append(sentence[start:end])
                if end == len(sentence):
                    break
                start = max(end - overlap, start + 1)
            continue

        if current and len(current) + len(sentence) + 1 > target:
            pieces.append(current)
            tail = current[-overlap:] if overlap else ""
            current = f"{tail} {sentence}".strip()
        else:
            current = f"{current} {sentence}".strip()

    if current:
        pieces.append(current)
    return pieces


def chunk_text(
    content: str, target: int = _TARGET_CHARS, overlap: int = _OVERLAP_CHARS
) -> list[str]:
    text = content.replace("\r\n", "\n").strip()
    if not text:
        return []

    paragraphs = re.split(r"\n\s*\n", text)
    chunks: list[str] = []
    current = ""

    for paragraph in paragraphs:
        paragraph = re.sub(r"[ \t]+", " ", paragraph.strip())
        if not paragraph:
            continue
        if len(paragraph) > target:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_long(paragraph, target, overlap))
            continue

        if current and len(current) + len(paragraph) + 2 > target:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}".strip()

    if current:
        chunks.append(current)
    return [chunk.strip() for chunk in chunks if chunk.strip()]


def tokenize(text: str) -> list[str]:
    return [
        token
        for token in _TOKEN_RE.findall(text.lower())
        if len(token) > 1 and token not in _STOPWORDS
    ]


def build_index(content: str) -> IndexBuild:
    """Chunk and embed source text without changing persisted index state."""

    pieces = chunk_text(content)
    if not pieces:
        raise NoIndexableTextError("The document contains no indexable text")

    identity = current_embedding_identity()
    if identity.has_vectors:
        if identity.dimensions != EMBEDDING_DIMENSIONS:
            raise EmbeddingDimensionMismatchError(
                "Configured embedding dimensions "
                f"{identity.dimensions} do not match the "
                f"{EMBEDDING_DIMENSIONS}-dimension knowledge index"
            )
        vectors: list[list[float] | None] = list(
            embed_texts(pieces, kind="passage", identity=identity)
        )
        for vector in vectors:
            if vector is None or len(vector) != EMBEDDING_DIMENSIONS:
                received = 0 if vector is None else len(vector)
                raise EmbeddingDimensionMismatchError(
                    "Embedding dimension mismatch: expected "
                    f"{EMBEDDING_DIMENSIONS}, received {received}"
                )
    else:
        vectors = [None] * len(pieces)

    return IndexBuild(
        text=content,
        pieces=pieces,
        vectors=vectors,
        tokens=[estimate_tokens(piece) for piece in pieces],
        identity=identity,
    )


def install_index(
    session: Session,
    document: KnowledgeDocument,
    build: IndexBuild,
) -> KnowledgeDocument:
    """Replace a document's chunks and counts in the caller's transaction."""

    existing = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
    ).all()
    for chunk in existing:
        session.delete(chunk)
    session.flush()

    for ordinal, piece in enumerate(build.pieces):
        session.add(
            KnowledgeChunk(
                document_id=document.id,
                ordinal=ordinal,
                text=piece,
                tokens=build.tokens[ordinal],
                embedding=build.vectors[ordinal],
            )
        )

    document.content = build.text
    document.chunks_count = len(build.pieces)
    document.tokens_count = build.total_tokens
    document.size_bytes = len(build.text.encode("utf-8"))
    document.embedding_identity = build.identity.as_dict() if build.identity else None
    document.status = "indexed"
    document.updated_at = utcnow()
    session.add(document)
    session.flush()
    return document


def reindex_document(session: Session, document: KnowledgeDocument) -> KnowledgeDocument:
    """Synchronously rebuild a document index (seed and test helper)."""

    build = build_index(document.content)
    return install_index(session, document, build)


def _empty_response(
    query: str, started: float, version_id: str | None = None
) -> KnowledgeSearchResponse:
    return KnowledgeSearchResponse(
        query=query,
        results=[],
        took_ms=round((time.perf_counter() - started) * 1000, 2),
        knowledge_index_version_id=version_id,
    )


def _legacy_embedding_identity(config: dict) -> EmbeddingIdentity:
    pinned = config.get("embedding") or {}
    # Only trust the structured identity when it actually carries a provider.
    # Older schema-1 snapshots stored the legacy base-URL key set instead, which
    # ``from_dict`` would turn into an empty, vector-less identity.
    if pinned.get("provider"):
        parsed = EmbeddingIdentity.from_dict(pinned)
        if parsed is not None:
            return parsed
    if pinned.get("embedding_base_url") and pinned.get("embedding_model"):
        return EmbeddingIdentity(
            provider="endpoint",
            model=str(pinned["embedding_model"]),
            revision=str(pinned.get("embedding_model_revision") or ""),
            dimensions=int(pinned.get("embedding_dimensions") or EMBEDDING_DIMENSIONS),
            endpoint=str(pinned["embedding_base_url"]).rstrip("/"),
            normalize=True,
            pooling="provider",
        )
    return lexical_identity()


def _version_identity(version: KnowledgeIndexVersion) -> EmbeddingIdentity:
    return EmbeddingIdentity(
        provider=version.provider,
        model=version.model,
        revision=version.model_revision,
        dimensions=version.dimensions,
        endpoint=version.endpoint,
        artifact=version.artifact,
        artifact_revision=version.artifact_revision,
        artifact_sha256=version.artifact_sha256,
        query_prefix=version.query_prefix,
        passage_prefix=version.passage_prefix,
        normalize=version.normalize,
        pooling=version.pooling,
    )


def _pinned_version(
    session: Session, version_id: str
) -> KnowledgeIndexVersion:
    version = session.get(KnowledgeIndexVersion, version_id)
    workspace_id = getattr(session, "workspace_id", None)
    if (
        version is None
        or version.status != "ready"
        or (workspace_id is not None and version.workspace_id != workspace_id)
    ):
        raise EmbeddingProviderError(
            f"Pinned knowledge index version '{version_id}' is unavailable or not ready"
        )
    return version


def _version_records(
    session: Session,
    version: KnowledgeIndexVersion,
    agent_id: str | None,
) -> tuple[list[KnowledgeDocument], list[KnowledgeChunk]]:
    rows = session.exec(
        select(KnowledgeIndexDocument).where(
            KnowledgeIndexDocument.version_id == version.id
        )
    ).all()
    if agent_id is not None:
        rows = [
            row
            for row in rows
            if not row.agent_ids or agent_id in row.agent_ids
        ]
    documents = [
        KnowledgeDocument(
            id=row.source_document_id,
            workspace_id=row.workspace_id,
            name=row.name,
            type=row.type,
            content="",
            size_bytes=row.size_bytes,
            chunks_count=row.chunks_count,
            tokens_count=row.tokens_count,
            status="indexed",
            revision=row.source_revision,
            agent_ids=list(row.agent_ids),
        )
        for row in rows
    ]
    if not documents:
        return documents, []
    document_ids = [document.id for document in documents]
    chunk_rows = session.exec(
        select(KnowledgeIndexChunk).where(
            KnowledgeIndexChunk.version_id == version.id,
            KnowledgeIndexChunk.source_document_id.in_(document_ids),
        )
    ).all()
    chunks = [
        KnowledgeChunk(
            id=row.id,
            workspace_id=row.workspace_id,
            document_id=row.source_document_id,
            ordinal=row.ordinal,
            text=row.text,
            tokens=row.tokens,
            embedding=list(map(float, row.embedding)) if row.embedding is not None else None,
        )
        for row in chunk_rows
    ]
    return documents, chunks


def _compatible_live_chunk_ids(
    documents: list[KnowledgeDocument],
    chunks: list[KnowledgeChunk],
    identity: EmbeddingIdentity,
) -> set[int]:
    """Only score vectors produced by a compatible model in the mutable draft index."""

    document_identities = {
        document.id: EmbeddingIdentity.from_dict(document.embedding_identity)
        for document in documents
    }
    compatible: set[int] = set()
    for chunk in chunks:
        if chunk.embedding is None:
            continue
        pinned = document_identities.get(chunk.document_id)
        if pinned is None or pinned.compatibility_key() == identity.compatibility_key():
            compatible.add(chunk.id or 0)
    return compatible


def search_knowledge(
    session: Session,
    query: str,
    *,
    agent_id: str | None = None,
    top_k: int = 5,
) -> KnowledgeSearchResponse:
    started = time.perf_counter()
    query_terms = set(tokenize(query))
    config = current_config.get()
    version: KnowledgeIndexVersion | None = None
    version_id: str | None = None

    if config is not None and config.get("knowledge_index_version_id"):
        version_id = str(config["knowledge_index_version_id"])
        version = _pinned_version(session, version_id)
        documents, chunks = _version_records(session, version, agent_id)
        identity = _version_identity(version)
    elif config is not None:
        if int(config.get("schema", 1) or 1) >= 2:
            raise EmbeddingProviderError(
                "Pinned knowledge index reference is missing from the execution snapshot"
            )
        documents = [
            KnowledgeDocument(**row) for row in (config.get("documents") or [])
        ]
        chunks = [KnowledgeChunk(**row) for row in (config.get("chunks") or [])]
        if agent_id is not None:
            documents = [
                document
                for document in documents
                if not document.agent_ids or agent_id in document.agent_ids
            ]
        identity = _legacy_embedding_identity(config)
    else:
        documents = session.exec(
            select(KnowledgeDocument).where(KnowledgeDocument.status == "indexed")
        ).all()
        if agent_id is not None:
            documents = [
                document
                for document in documents
                if not document.agent_ids or agent_id in document.agent_ids
            ]
        identity = current_embedding_identity()

    if not query_terms or not documents:
        return _empty_response(query, started, version_id)

    document_lookup = {document.id: document for document in documents}
    if version is None and config is None:
        chunks = session.exec(
            select(KnowledgeChunk).where(
                KnowledgeChunk.document_id.in_(list(document_lookup.keys()))
            )
        ).all()
    elif config is not None and version is None:
        chunks = [chunk for chunk in chunks if chunk.document_id in document_lookup]
    if not chunks:
        return _empty_response(query, started, version_id)

    token_counts = {chunk.id: Counter(tokenize(chunk.text)) for chunk in chunks}
    document_frequency: Counter[str] = Counter()
    for counts in token_counts.values():
        for term in query_terms:
            if counts.get(term):
                document_frequency[term] += 1

    query_embedding: list[float] | None = None
    if identity.has_vectors:
        query_embedding = embed_text(query, kind="query", identity=identity)

    semantic: dict[int, float] = {}
    allowed_live_ids: set[int] | None = None
    if config is None and query_embedding is not None:
        allowed_live_ids = _compatible_live_chunk_ids(documents, chunks, identity)
    if (
        query_embedding is not None
        and session.get_bind().dialect.name == "postgresql"
    ):
        try:
            if version is not None:
                distance = KnowledgeIndexChunk.embedding.cosine_distance(query_embedding)
                rows = session.exec(
                    select(KnowledgeIndexChunk.id, distance)
                    .where(
                        KnowledgeIndexChunk.version_id == version.id,
                        KnowledgeIndexChunk.source_document_id.in_(
                            list(document_lookup.keys())
                        ),
                    )
                    .order_by(distance)
                    .limit(max(top_k * 8, 40))
                ).all()
            elif config is None:
                distance = KnowledgeChunk.embedding.cosine_distance(query_embedding)
                rows = session.exec(
                    select(KnowledgeChunk.id, distance)
                    .where(
                        KnowledgeChunk.document_id.in_(list(document_lookup.keys()))
                    )
                    .order_by(distance)
                    .limit(max(top_k * 8, 40))
                ).all()
            else:
                rows = []
            for chunk_id, distance_value in rows:
                if chunk_id is not None and distance_value is not None:
                    semantic[chunk_id] = max(0.0, 1.0 - float(distance_value))
        except Exception as exc:  # pragma: no cover - falls back to in-process scoring
            logger.warning("Vector search fell back to in-process scoring: %s", exc)
            semantic = {}
    if query_embedding is not None and not semantic:
        for chunk in chunks:
            if allowed_live_ids is not None and (chunk.id or 0) not in allowed_live_ids:
                continue
            semantic[chunk.id or 0] = max(
                0.0, cosine_similarity(query_embedding, chunk.embedding or [])
            )
    elif query_embedding is not None and allowed_live_ids is not None:
        semantic = {
            chunk_id: score
            for chunk_id, score in semantic.items()
            if chunk_id in allowed_live_ids
        }

    total_chunks = len(chunks)
    scored: list[tuple[float, KnowledgeChunk]] = []

    for chunk in chunks:
        counts = token_counts[chunk.id]
        lexical = 0.0
        matched = 0
        for term in query_terms:
            frequency = counts.get(term, 0)
            if not frequency:
                continue
            matched += 1
            inverse_frequency = math.log((total_chunks + 1) / (document_frequency[term] + 1)) + 1
            lexical += (1 + math.log(frequency)) * inverse_frequency
        if lexical > 0:
            coverage = matched / len(query_terms)
            lexical *= 0.5 + coverage

        similarity = semantic.get(chunk.id or 0, 0.0)
        score = lexical * (1.0 + 0.2 * similarity)
        if lexical <= 0:
            if not identity.has_vectors or similarity < 0.35:
                continue
            score = similarity
        scored.append((score, chunk))

    scored.sort(key=lambda item: (-item[0], item[1].document_id, item[1].ordinal))
    results = [
        KnowledgeSearchHit(
            chunk_id=chunk.id or 0,
            document_id=chunk.document_id,
            document_name=document_lookup[chunk.document_id].name,
            ordinal=chunk.ordinal,
            text=chunk.text,
            score=round(score, 4),
        )
        for score, chunk in scored[:top_k]
    ]

    return KnowledgeSearchResponse(
        query=query,
        results=results,
        took_ms=round((time.perf_counter() - started) * 1000, 2),
        knowledge_index_version_id=version_id,
    )
