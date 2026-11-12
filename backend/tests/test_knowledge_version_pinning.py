"""Version pinning, legacy snapshots and embedding-identity enforcement."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.core.config import get_settings
from app.core.db import TenantSession
from app.embeddings import (
    EmbeddingModelMismatchError,
    clear_embedding_cache,
    current_embedding_identity,
)
from app.execution_config import execution_config
from app.knowledge import IndexBuild, search_knowledge
from app.knowledge_indexes import process_index_job, version_references
from app.knowledge_jobs import process_job
from app.models import (
    Agent,
    KnowledgeIndex,
    KnowledgeIndexChunk,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    KnowledgeJob,
    RuntimeSession,
    utcnow,
)
from app.publication import AgentRelease
from app.seed import DEMO_WORKSPACE_ID
from app.services import agent_snapshot

AGENT = "hotel-reservation-agent"
LEGACY_DOCUMENT_ID = "doc_legacy_inline"
LEGACY_TEXT = (
    "Legacy Zephyr support policy. Legacy Zephyr refunds are processed within "
    "two business days."
)
TEXT_A = (
    "Zephyr support policy version alpha. Zephyr refunds are processed within "
    "five business days."
)
TEXT_B = (
    "Zephyr support policy version bravo. Zephyr refunds are processed within "
    "ten business days."
)


def _queued_document_jobs(engine) -> list[str]:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return [
            job.id
            for job in session.exec(
                select(KnowledgeJob).where(KnowledgeJob.status == "queued")
            ).all()
        ]


def _queued_index_jobs(engine) -> list[str]:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return [
            job.id
            for job in session.exec(
                select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
            ).all()
        ]


def _run_document_jobs(engine, **kwargs) -> list[dict]:
    return [
        process_job(
            job_id,
            DEMO_WORKSPACE_ID,
            engine=engine,
            publish=lambda *_: True,
            publish_index=lambda *_: True,
            **kwargs,
        )
        for job_id in _queued_document_jobs(engine)
    ]


def _run_index_jobs(engine, **kwargs) -> list[dict]:
    return [
        process_index_job(
            job_id,
            DEMO_WORKSPACE_ID,
            engine=engine,
            publish=lambda *_: True,
            **kwargs,
        )
        for job_id in _queued_index_jobs(engine)
    ]


def _create_document(client: TestClient, content: str = TEXT_A) -> str:
    response = client.post(
        "/api/v1/knowledge/documents",
        json={"name": "Zephyr policy", "type": "Text", "content": content},
    )
    assert response.status_code == 202, response.text
    return response.json()["document"]["id"]


def _active_version(engine) -> KnowledgeIndexVersion:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index is not None and index.active_version_id
        version = session.get(KnowledgeIndexVersion, index.active_version_id)
        assert version is not None
        return version


def _attach_llm_connection(client: TestClient) -> None:
    created = client.post(
        "/api/v1/provider-connections",
        json={
            "name": "Test LLM",
            "kind": "llm",
            "endpoint": "https://api.openai.com/v1",
            "model": "test-model",
            "api_key": "test-key",
        },
    )
    assert created.status_code == 201, created.text
    bound = client.put(
        f"/api/v1/provider-connections/agents/{AGENT}",
        json={"llm_connection_id": created.json()["id"]},
    )
    assert bound.status_code == 200, bound.text


def _endpoint_builder(text: str) -> IndexBuild:
    return IndexBuild(
        text=text,
        pieces=[text],
        vectors=[[0.02] * 768],
        tokens=[max(1, len(text) // 4)],
        identity=current_embedding_identity(),
    )


def _legacy_schema1_snapshot(agent: Agent) -> dict:
    """Schema-1 snapshots embedded knowledge documents and chunks inline."""

    document = {
        "id": LEGACY_DOCUMENT_ID,
        "workspace_id": DEMO_WORKSPACE_ID,
        "name": "Legacy Zephyr Policy",
        "type": "Text",
        "content": LEGACY_TEXT,
        "size_bytes": len(LEGACY_TEXT.encode("utf-8")),
        "chunks_count": 1,
        "tokens_count": 12,
        "status": "indexed",
        "revision": 3,
        "embedding_identity": None,
        "agent_ids": [AGENT],
    }
    chunk = {
        "id": 910001,
        "workspace_id": DEMO_WORKSPACE_ID,
        "document_id": LEGACY_DOCUMENT_ID,
        "ordinal": 0,
        "text": LEGACY_TEXT,
        "tokens": 12,
        # Schema-1 snapshots could carry vectors inline even though the
        # deployment may now run without an embedding provider.
        "embedding": [0.25] * 768,
    }
    return {
        "schema": 1,
        "embedding": {
            "embedding_base_url": "",
            "embedding_model": "",
            "embedding_dimensions": 768,
        },
        "documents": [document],
        "chunks": [chunk],
        "agent": agent_snapshot(agent),
        "providers": {"llm": None, "speech": None},
        "tools": [],
        "guardrails": [],
        "procedures": [],
        "workflow": None,
    }


def test_schema1_inline_snapshot_remains_readable(client: TestClient, engine) -> None:
    # A ready workspace version exists alongside the legacy snapshot.
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    workspace_version = _active_version(engine)
    assert workspace_version.status == "ready"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        agent = session.get(Agent, AGENT)
        assert agent is not None
        snapshot = _legacy_schema1_snapshot(agent)
        release = AgentRelease(
            id="rel_legacy_schema1",
            workspace_id=DEMO_WORKSPACE_ID,
            agent_id=AGENT,
            label="Legacy inline snapshot",
            digest="0" * 64,
            knowledge_index_version_id=None,
            snapshot=snapshot,
            created_by="usr_inni",
            created_at=utcnow(),
        )
        session.add(release)
        session.commit()
        release_id = release.id

        with execution_config(snapshot):
            result = search_knowledge(
                session, "legacy zephyr refunds", agent_id=AGENT, top_k=3
            )

    assert result.knowledge_index_version_id is None
    assert result.results
    assert result.results[0].document_id == LEGACY_DOCUMENT_ID
    assert "Legacy Zephyr" in result.results[0].text

    listed = client.get(f"/api/v1/agents/{AGENT}/releases")
    assert listed.status_code == 200, listed.text
    assert release_id in {item["id"] for item in listed.json()}

    started = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": AGENT, "release_id": release_id, "preview": True},
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, session_id)
        assert runtime is not None
        assert runtime.release_id == release_id
        assert runtime.knowledge_index_version_id is None
        assert runtime.execution_snapshot["schema"] == 1
        assert runtime.execution_snapshot.get("knowledge_index_version_id") is None
        with execution_config(runtime.execution_snapshot):
            session_result = search_knowledge(
                session, "legacy zephyr refunds", agent_id=AGENT, top_k=3
            )

    assert session_result.knowledge_index_version_id is None
    assert session_result.results[0].document_id == LEGACY_DOCUMENT_ID

    read_back = client.get(f"/api/v1/runtime/sessions/{session_id}")
    assert read_back.status_code == 200, read_back.text


def test_release_and_session_keep_version_a_while_live_moves_to_b(
    client: TestClient, engine
) -> None:
    document_id = _create_document(client, TEXT_A)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    version_a = _active_version(engine)
    _attach_llm_connection(client)

    published = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "A"})
    assert published.status_code == 201, published.text
    release_id = published.json()["id"]
    assert published.json()["knowledge_index_version_id"] == version_a.id

    started = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]

    patched = client.patch(
        f"/api/v1/knowledge/documents/{document_id}", json={"content": TEXT_B}
    )
    assert patched.status_code == 202, patched.text
    _run_document_jobs(engine)
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version_b = _active_version(engine)
    assert version_b.id != version_a.id

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        release = session.get(AgentRelease, release_id)
        runtime = session.get(RuntimeSession, session_id)
        assert release is not None and runtime is not None
        assert release.knowledge_index_version_id == version_a.id
        assert release.snapshot["knowledge_index_version_id"] == version_a.id
        assert runtime.knowledge_index_version_id == version_a.id
        assert runtime.execution_snapshot["knowledge_index_version_id"] == version_a.id

        with execution_config(release.snapshot):
            release_result = search_knowledge(
                session, "zephyr refunds", agent_id=AGENT, top_k=3
            )
        with execution_config(runtime.execution_snapshot):
            session_result = search_knowledge(
                session, "zephyr refunds", agent_id=AGENT, top_k=3
            )
        live_result = search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)

    assert release_result.knowledge_index_version_id == version_a.id
    assert release_result.results
    assert "five business days" in release_result.results[0].text
    assert session_result.knowledge_index_version_id == version_a.id
    assert session_result.results
    assert "five business days" in session_result.results[0].text
    assert live_result.knowledge_index_version_id is None
    assert live_result.results
    assert "ten business days" in live_result.results[0].text

    blocked = client.delete(f"/api/v1/knowledge/indexes/{version_a.id}")
    assert blocked.status_code == 409, blocked.text
    assert "pinned" in blocked.json()["detail"].lower()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert version_references(session, version_a.id) == {
            "releases": 1,
            "sessions": 1,
        }
    assert client.get(f"/api/v1/runtime/sessions/{session_id}").status_code == 200

    # Build two newer versions so an unreferenced older version can be removed.
    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version_c = _active_version(engine)
    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version_d = _active_version(engine)
    assert len({version_a.id, version_b.id, version_c.id, version_d.id}) == 4

    removed = client.delete(f"/api/v1/knowledge/indexes/{version_c.id}")
    assert removed.status_code == 204, removed.text
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(KnowledgeIndexVersion, version_c.id) is None
        assert session.get(KnowledgeIndexVersion, version_a.id) is not None


def test_lexical_version_searches_without_vectors_and_rejects_endpoint_identity(
    client: TestClient, engine, monkeypatch
) -> None:
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "lexical")
    get_settings.cache_clear()
    clear_embedding_cache()

    _create_document(client, TEXT_A)
    assert _run_document_jobs(engine)[0]["status"] == "completed"
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    lexical_version = _active_version(engine)
    assert lexical_version.provider == "lexical"
    assert lexical_version.model == "lexical"
    assert lexical_version.model_revision == ""
    assert lexical_version.dimensions == 768

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        chunks = session.exec(
            select(KnowledgeIndexChunk).where(
                KnowledgeIndexChunk.version_id == lexical_version.id
            )
        ).all()
        assert chunks
        assert all(chunk.embedding is None for chunk in chunks)

    started = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, session_id)
        assert runtime is not None
        assert runtime.knowledge_index_version_id == lexical_version.id
        snapshot = runtime.execution_snapshot
        with execution_config(snapshot):
            pinned = search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)
        live = search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)

    assert pinned.knowledge_index_version_id == lexical_version.id
    assert pinned.results
    assert "five business days" in pinned.results[0].text
    assert live.knowledge_index_version_id is None
    assert live.results

    # Build a ready version with a different, endpoint-based identity.
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "endpoint")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "https://embeddings.example/v1")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "model-a")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL_REVISION", "revision-a")
    get_settings.cache_clear()
    clear_embedding_cache()

    _create_document(client, TEXT_B)
    assert (
        _run_document_jobs(engine, index_builder=_endpoint_builder)[0]["status"]
        == "completed"
    )
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    endpoint_version = _active_version(engine)
    assert endpoint_version.provider == "endpoint"

    # The version is still ready, but lexical configuration cannot query it.
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "lexical")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "")
    get_settings.cache_clear()
    clear_embedding_cache()

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        with execution_config(
            {"schema": 2, "knowledge_index_version_id": endpoint_version.id}
        ):
            with pytest.raises(
                EmbeddingModelMismatchError, match="Embedding model mismatch"
            ):
                search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)


def test_endpoint_model_revision_mismatch_is_explicit_and_never_calls_http(
    client: TestClient, engine, monkeypatch
) -> None:
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "endpoint")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "https://embeddings.example/v1")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "model-a")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL_REVISION", "revision-a")
    get_settings.cache_clear()
    clear_embedding_cache()

    calls: list[tuple[str, ...]] = []

    def fake_endpoint_embed(texts, *, identity, kind):
        calls.append(tuple(texts))
        return [[0.02] * 768 for _ in texts]

    monkeypatch.setattr("app.embeddings._endpoint_embed", fake_endpoint_embed)

    _create_document(client, TEXT_A)
    assert (
        _run_document_jobs(engine, index_builder=_endpoint_builder)[0]["status"]
        == "completed"
    )
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version = _active_version(engine)
    assert version.provider == "endpoint"
    assert version.model == "model-a"
    assert version.model_revision == "revision-a"
    assert version.endpoint == "https://embeddings.example/v1"

    started = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, session_id)
        assert runtime is not None
        assert runtime.knowledge_index_version_id == version.id
        snapshot = runtime.execution_snapshot
        with execution_config(snapshot):
            matched = search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)

    assert matched.knowledge_index_version_id == version.id
    assert matched.results
    assert len(calls) == 1

    # A different endpoint model/revision must fail before any provider call.
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "model-b")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL_REVISION", "revision-b")
    get_settings.cache_clear()
    clear_embedding_cache()

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        with execution_config(snapshot):
            with pytest.raises(EmbeddingModelMismatchError) as excinfo:
                search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)

    message = str(excinfo.value)
    assert "Embedding model mismatch" in message
    assert "model-a" in message
    assert "model-b" in message
    assert len(calls) == 1
