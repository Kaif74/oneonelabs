import math
import re
import time
from collections import Counter
from dataclasses import dataclass

from sqlmodel import Session, select

from app.core.config import get_settings
from app.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    cosine_similarity,
    embed_text,
    embed_texts,
)
from app.execution_config import current_config
from app.models import EMBEDDING_DIMENSIONS, KnowledgeChunk, KnowledgeDocument, utcnow
from app.schemas import KnowledgeSearchHit, KnowledgeSearchResponse


class NoIndexableTextError(ValueError):
    """The source produced no searchable chunks."""


@dataclass(frozen=True)
class IndexBuild:
    text: str
    pieces: list[str]
    vectors: list[list[float] | None]
    tokens: list[int]

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens)

_TARGET_CHARS = 900
_OVERLAP_CHARS = 120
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

    settings = get_settings()
    if settings.embedding_configured:
        if settings.embedding_dimensions != EMBEDDING_DIMENSIONS:
            raise EmbeddingDimensionMismatchError(
                "Configured embedding dimensions "
                f"{settings.embedding_dimensions} do not match the "
                f"{EMBEDDING_DIMENSIONS}-dimension knowledge index"
            )
        vectors: list[list[float] | None] = list(embed_texts(pieces))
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
    document.status = "indexed"
    document.updated_at = utcnow()
    session.add(document)
    session.flush()
    return document


def reindex_document(session: Session, document: KnowledgeDocument) -> KnowledgeDocument:
    """Synchronously rebuild a document index (seed and test helper)."""

    build = build_index(document.content)
    return install_index(session, document, build)


def search_knowledge(
    session: Session,
    query: str,
    *,
    agent_id: str | None = None,
    top_k: int = 5,
) -> KnowledgeSearchResponse:
    started = time.perf_counter()
    query_terms = set(tokenize(query))

    documents = session.exec(
        select(KnowledgeDocument).where(KnowledgeDocument.status == "indexed")
    ).all()
    config = current_config.get()
    if config is not None:
        documents = [KnowledgeDocument(**row) for row in config["documents"]]
    if agent_id is not None:
        documents = [
            document
            for document in documents
            if not document.agent_ids or agent_id in document.agent_ids
        ]

    if not query_terms or not documents:
        return KnowledgeSearchResponse(
            query=query,
            results=[],
            took_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    document_lookup = {document.id: document for document in documents}
    chunks = session.exec(
        select(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(list(document_lookup.keys())))
    ).all()
    if config is not None:
        chunks = [KnowledgeChunk(**row) for row in config["chunks"]]

    if not chunks:
        return KnowledgeSearchResponse(
            query=query,
            results=[],
            took_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    token_counts = {chunk.id: Counter(tokenize(chunk.text)) for chunk in chunks}
    document_frequency: Counter[str] = Counter()
    for counts in token_counts.values():
        for term in query_terms:
            if counts.get(term):
                document_frequency[term] += 1

    settings = get_settings()
    query_embedding: list[float] | None = None
    if config is not None:
        pinned = config["embedding"]
        if not pinned["embedding_base_url"]:
            settings = settings.model_copy(update={"embedding_base_url": "", "embedding_model": ""})
        elif any(getattr(settings, key) != value for key, value in pinned.items()):
            raise EmbeddingProviderError("Pinned embedding configuration is unavailable")
    semantic: dict[int, float] = {}
    if settings.embedding_configured:
        query_embedding = embed_text(query)
    if (
        query_embedding is not None
        and config is None
        and session.get_bind().dialect.name == "postgresql"
    ):
        try:
            rows = session.exec(
                select(
                    KnowledgeChunk.id,
                    KnowledgeChunk.embedding.cosine_distance(query_embedding),
                )
                .where(KnowledgeChunk.document_id.in_(list(document_lookup.keys())))
                .order_by(KnowledgeChunk.embedding.cosine_distance(query_embedding))
                .limit(max(top_k * 8, 40))
            ).all()
            for chunk_id, distance in rows:
                if chunk_id is not None:
                    semantic[chunk_id] = max(0.0, 1.0 - float(distance))
        except Exception:  # pragma: no cover - falls back to in-process scoring
            semantic = {}
    elif query_embedding is not None:
        for chunk in chunks:
            semantic[chunk.id or 0] = max(
                0.0, cosine_similarity(query_embedding, chunk.embedding or [])
            )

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
            if not settings.embedding_configured or similarity < 0.35:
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
    )
