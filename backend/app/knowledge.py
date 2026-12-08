import logging
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import case, func, or_
from sqlmodel import Session, select

from app.core.config import get_settings
from app.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingIdentity,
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
    WorkspacePurgeMarker,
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


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def knowledge_revoked_at(session: Session) -> datetime | None:
    """Return the workspace knowledge revocation boundary, if a purge set one.

    The boundary is written inside a purge transaction, so it only becomes
    visible once that purge commits. A session without a workspace (for example
    a bare SQLModel ``Session``) has no boundary.
    """

    workspace_id = getattr(session, "workspace_id", None)
    if workspace_id is None:
        return None
    marker = session.get(WorkspacePurgeMarker, workspace_id)
    if marker is None or marker.knowledge_revoked_at is None:
        return None
    return _as_utc(marker.knowledge_revoked_at)


def revoked(created_at: datetime | None, boundary: datetime | None) -> bool:
    """True when a record predates the purge boundary and must not be served.

    The comparison is strict (``created_at < boundary``): a record created at or
    after the purge instant is post-purge material. Records that share the exact
    purge timestamp keep working, which matters because the boundary and a
    freshly built version can be stamped from the same monotonic purge instant
    and clocks can collide; only material captured strictly before the purge is
    considered revoked. This also lets a version built after the purge (its
    ``created_at`` is greater than the boundary) remain retrievable.
    """

    if boundary is None or created_at is None:
        return False
    return _as_utc(created_at) < _as_utc(boundary)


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
) -> KnowledgeIndexVersion | None:
    """Load a ready pinned version, or ``None`` when it is unavailable.

    Availability is reported instead of raised so a revoked or missing version
    degrades retrieval to an empty answer rather than failing the turn.
    """

    version = session.get(KnowledgeIndexVersion, version_id)
    workspace_id = getattr(session, "workspace_id", None)
    if (
        version is None
        or version.status != "ready"
        or (workspace_id is not None and version.workspace_id != workspace_id)
    ):
        return None
    return version


def _version_documents(
    session: Session,
    version: KnowledgeIndexVersion,
    agent_id: str | None,
) -> list[KnowledgeDocument]:
    """Load a version's document metadata, filtered by agent visibility.

    Only metadata is read here. Chunk text and vectors are selected separately
    so a search never materializes the whole snapshot just to rank it.
    """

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
    return [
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


def _chunk_storage(
    version_id: str | None,
) -> tuple[type[KnowledgeChunk] | type[KnowledgeIndexChunk], object]:
    """Return the chunk table and its source-document column for a scope."""

    if version_id is not None:
        return KnowledgeIndexChunk, KnowledgeIndexChunk.source_document_id
    return KnowledgeChunk, KnowledgeChunk.document_id


def _term_like(column, term: str):
    """A case-insensitive ``%term%`` predicate with LIKE wildcards escaped."""

    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return func.lower(column).like(f"%{escaped}%", escape="\\")


def _candidate_chunk_ids(
    session: Session,
    query_terms: set[str],
    *,
    version_id: str | None,
    document_ids: list[str] | None,
    agent_id: str | None = None,
    limit: int,
    top_k: int,
    query_embedding: list[float] | None = None,
    has_vectors: bool = False,
) -> list[int] | None:
    """Select a bounded set of candidate chunk ids in storage.

    The workspace (tenant session), version and document filters are applied in
    the same query as the lexical prefilter. Document-level agent visibility is
    folded into ``document_ids`` by the caller using the exact existing
    semantics (an empty ``agent_ids`` is visible to every agent; otherwise the
    agent must be listed), so no agent lives outside the candidate set.

    The prefilter keeps every chunk that contains at least one query term: a
    chunk matching no term can never score lexically, so dropping it preserves
    lexical results. On PostgreSQL the indexed vector lookup is unioned in so
    semantic-only matches survive. On engines without a vector index, a lexical
    candidate set below the recall floor cannot safely stand in for a full scan,
    so ``None`` is returned and the caller falls back to loading every chunk.
    """

    if document_ids is not None and not document_ids:
        return []
    model, _document_column = _chunk_storage(version_id)
    clauses: list = []
    if version_id is not None:
        clauses.append(KnowledgeIndexChunk.version_id == version_id)
    if document_ids is not None:
        source_column = (
            KnowledgeIndexChunk.source_document_id
            if version_id is not None
            else KnowledgeChunk.document_id
        )
        clauses.append(source_column.in_(list(document_ids)))

    predicates = [_term_like(model.text, term) for term in sorted(query_terms)]
    lexical_ids: list[int] = []
    if predicates:
        # Prefer chunks that match more query terms when the bound truncates.
        match_count = case((predicates[0], 1), else_=0)
        for predicate in predicates[1:]:
            match_count = match_count + case((predicate, 1), else_=0)
        lexical_ids = [
            int(chunk_id)
            for chunk_id in session.exec(
                select(model.id)
                .where(*clauses, or_(*predicates))
                .order_by(match_count.desc(), model.id)
                .limit(limit)
            ).all()
            if chunk_id is not None
        ]

    if has_vectors and query_embedding is not None:
        if session.get_bind().dialect.name == "postgresql":
            distance = model.embedding.cosine_distance(query_embedding)
            vector_ids = [
                int(chunk_id)
                for chunk_id in session.exec(
                    select(model.id)
                    .where(*clauses)
                    .order_by(distance)
                    .limit(max(top_k * 8, 40))
                ).all()
                if chunk_id is not None
            ]
            return sorted(set(lexical_ids) | set(vector_ids))
        if len(lexical_ids) < max(top_k * 4, 25):
            return None
    return lexical_ids


def _load_candidate_chunks(
    session: Session,
    *,
    version_id: str | None,
    document_ids: list[str] | None,
    candidate_ids: list[int] | None,
) -> list[KnowledgeChunk]:
    """Materialize full chunk rows (text and embedding) for the candidate set."""

    model, document_column = _chunk_storage(version_id)
    clauses: list = []
    if version_id is not None:
        clauses.append(KnowledgeIndexChunk.version_id == version_id)
    if candidate_ids is not None:
        if not candidate_ids:
            return []
        clauses.append(model.id.in_(list(candidate_ids)))
    elif document_ids is not None:
        if not document_ids:
            return []
        clauses.append(document_column.in_(list(document_ids)))
    rows = session.exec(select(model).where(*clauses)).all()
    return [
        KnowledgeChunk(
            id=row.id,
            workspace_id=row.workspace_id,
            document_id=(
                row.source_document_id if version_id is not None else row.document_id
            ),
            ordinal=row.ordinal,
            text=row.text,
            tokens=row.tokens,
            embedding=(
                list(map(float, row.embedding)) if row.embedding is not None else None
            ),
        )
        for row in rows
    ]


def _count_chunks(
    session: Session,
    *,
    version_id: str | None,
    document_ids: list[str] | None,
) -> int:
    """Count every chunk in scope without loading text or vectors.

    The lexical score's inverse document frequency uses the full scope size, so
    bounding the candidate set must not change it.
    """

    if document_ids is not None and not document_ids:
        return 0
    model, _document_column = _chunk_storage(version_id)
    clauses: list = []
    if version_id is not None:
        clauses.append(KnowledgeIndexChunk.version_id == version_id)
    if document_ids is not None:
        source_column = (
            KnowledgeIndexChunk.source_document_id
            if version_id is not None
            else KnowledgeChunk.document_id
        )
        clauses.append(source_column.in_(list(document_ids)))
    count = session.exec(
        select(func.count()).select_from(model).where(*clauses)
    ).one()
    return int(count or 0)


def _legacy_candidate_ids(
    chunks: list[KnowledgeChunk],
    query_terms: set[str],
    *,
    document_ids: set[str],
    limit: int,
    top_k: int,
    has_vectors: bool,
) -> list[int] | None:
    """Bound an inline schema-1 snapshot's candidates in memory.

    The snapshot is already resident, so this only avoids tokenizing and scoring
    chunks that cannot match. Vectors need the same recall guard as SQLite: when
    too few chunks match lexically, ``None`` keeps the whole visible snapshot in
    play instead of dropping a possible semantic-only match.
    """

    terms = [term.lower() for term in query_terms]
    matched: list[int] = []
    for chunk in chunks:
        if chunk.document_id not in document_ids:
            continue
        text = chunk.text.lower()
        if any(term in text for term in terms):
            matched.append(chunk.id or 0)
    if has_vectors and len(matched) < max(top_k * 4, 25):
        return None
    return matched[:limit]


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
    """Rank knowledge chunks for a query, honoring a workspace purge boundary.

    A committed purge writes a workspace revocation boundary. Retrieval then
    refuses material captured before it:

    * a schema-2 pinned version that is missing, not ready, or created before
      the boundary yields an empty response (the turn still runs, just without
      knowledge);
    * a schema-2 snapshot with no pinned reference yields an empty response;
    * legacy schema-1 inline ``documents``/``chunks`` are never served once a
      boundary exists, because that snapshot predates the purge; and
    * the mutable draft path excludes documents created before the boundary
      (and therefore their chunks).
    """

    started = time.perf_counter()
    query_terms = set(tokenize(query))
    config = current_config.get()
    boundary = knowledge_revoked_at(session)
    version: KnowledgeIndexVersion | None = None
    version_id: str | None = None

    if config is not None and config.get("knowledge_index_version_id"):
        version_id = str(config["knowledge_index_version_id"])
        version = _pinned_version(session, version_id)
        if version is None or revoked(version.created_at, boundary):
            return _empty_response(query, started, version_id)
        documents = _version_documents(session, version, agent_id)
        identity = _version_identity(version)
    elif config is not None:
        if int(config.get("schema", 1) or 1) >= 2:
            # A schema-2 snapshot without a pinned reference cannot retrieve
            # knowledge; answer without it instead of failing the turn.
            return _empty_response(query, started)
        if boundary is not None:
            # Inline schema-1 knowledge predates the revocation boundary, so its
            # embedded copies must not be trusted once the workspace purged.
            return _empty_response(query, started)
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
        documents = [
            document
            for document in documents
            if not revoked(document.created_at, boundary)
        ]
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
    document_ids = list(document_lookup.keys())
    candidate_limit = get_settings().knowledge_search_candidate_limit

    query_embedding: list[float] | None = None
    if identity.has_vectors:
        query_embedding = embed_text(query, kind="query", identity=identity)

    if config is not None and version is None:
        # Legacy schema-1 inline snapshot: rows are already resident. Bound the
        # set that is tokenized and scored, then keep the full-scope count so
        # inverse document frequency is unchanged.
        visible = [
            chunk for chunk in chunks if chunk.document_id in document_lookup
        ]
        total_chunks = len(visible)
        candidate_ids = _legacy_candidate_ids(
            visible,
            query_terms,
            document_ids=set(document_ids),
            limit=candidate_limit,
            top_k=top_k,
            has_vectors=identity.has_vectors,
        )
        if candidate_ids is not None:
            allowed = set(candidate_ids)
            visible = [chunk for chunk in visible if (chunk.id or 0) in allowed]
        chunks = visible
    else:
        active_version_id = version.id if version is not None else None
        candidate_ids = _candidate_chunk_ids(
            session,
            query_terms,
            version_id=active_version_id,
            document_ids=document_ids,
            agent_id=agent_id,
            limit=candidate_limit,
            top_k=top_k,
            query_embedding=query_embedding,
            has_vectors=identity.has_vectors,
        )
        chunks = _load_candidate_chunks(
            session,
            version_id=active_version_id,
            document_ids=document_ids,
            candidate_ids=candidate_ids,
        )
        total_chunks = _count_chunks(
            session, version_id=active_version_id, document_ids=document_ids
        )

    if not chunks:
        return _empty_response(query, started, version_id)

    token_counts = {chunk.id: Counter(tokenize(chunk.text)) for chunk in chunks}
    document_frequency: Counter[str] = Counter()
    for counts in token_counts.values():
        for term in query_terms:
            if counts.get(term):
                document_frequency[term] += 1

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
