import math
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable
from sqlmodel import Session, select

from app.embeddings import cosine_similarity, embed_text, hashed_embedding
from app.models import KnowledgeChunk


def test_hashed_embedding_is_deterministic_and_normalized() -> None:
    first = hashed_embedding("cancellation policy and refunds")
    second = hashed_embedding("cancellation policy and refunds")
    assert first == second
    assert len(first) == 768
    assert math.isclose(sum(value * value for value in first), 1.0, rel_tol=1e-6)
    assert cosine_similarity(first, second) > 0.99


def test_embed_text_uses_local_provider_by_default() -> None:
    vector = embed_text("room service hours")
    assert len(vector) == 768
    assert any(value != 0 for value in vector)


def test_seeded_chunks_have_embeddings(engine) -> None:
    with Session(engine) as session:
        chunks = session.exec(select(KnowledgeChunk)).all()
    assert chunks
    assert all(chunk.embedding is not None for chunk in chunks)
    assert all(len(chunk.embedding or []) == 768 for chunk in chunks)


def test_postgres_schema_uses_vector_column() -> None:
    ddl = str(CreateTable(KnowledgeChunk.__table__).compile(dialect=postgresql.dialect()))
    assert "VECTOR(768)" in ddl
    expression = KnowledgeChunk.embedding.cosine_distance([0.0] * 768)
    compiled = str(expression.compile(dialect=postgresql.dialect()))
    assert "<=>" in compiled


def test_auth_required_rejects_anonymous(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(
        "app.api.deps.get_settings",
        lambda: SimpleNamespace(auth_required=True),
    )
    client.cookies.clear()
    assert client.get("/api/v1/agents").status_code == 401
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "inni@oneonelabs.dev", "password": "oneone-demo"},
    )
    assert login.status_code == 200
    assert client.get("/api/v1/agents").status_code == 200
