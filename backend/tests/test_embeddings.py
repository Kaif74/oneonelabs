import math

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable
from sqlmodel import Session, select

from app.embeddings import (
    EmbeddingProviderError,
    EmbeddingUnavailableError,
    cosine_similarity,
    embed_text,
    embed_texts,
)
from app.models import KnowledgeChunk


def test_embedding_requires_a_configured_provider() -> None:
    with pytest.raises(EmbeddingUnavailableError):
        embed_text("cancellation policy and refunds")
    with pytest.raises(EmbeddingUnavailableError):
        embed_texts(["room service hours", "late checkout"])


def test_embed_texts_returns_empty_for_empty_input() -> None:
    assert embed_texts([]) == []


def test_cosine_similarity_bounds() -> None:
    first = [1.0, 0.0, 0.0]
    second = [1.0, 0.0, 0.0]
    third = [0.0, 1.0, 0.0]
    assert math.isclose(cosine_similarity(first, second), 1.0)
    assert math.isclose(cosine_similarity(first, third), 0.0)
    assert cosine_similarity([], first) == 0.0
    with pytest.raises(EmbeddingProviderError, match="dimension mismatch"):
        cosine_similarity(first, [1.0, 0.0])


def test_seeded_chunks_are_lexical_without_a_provider(engine) -> None:
    with Session(engine) as session:
        chunks = session.exec(select(KnowledgeChunk)).all()
    assert chunks
    assert all(chunk.embedding is None for chunk in chunks)


def test_postgres_schema_uses_vector_column() -> None:
    ddl = str(CreateTable(KnowledgeChunk.__table__).compile(dialect=postgresql.dialect()))
    assert "VECTOR(768)" in ddl
    expression = KnowledgeChunk.embedding.cosine_distance([0.0] * 768)
    compiled = str(expression.compile(dialect=postgresql.dialect()))
    assert "<=>" in compiled
