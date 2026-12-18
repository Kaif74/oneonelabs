"""Version pinning, legacy snapshots and embedding-identity enforcement."""

import copy
import json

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
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    KnowledgeJob,
    RuntimeSession,
    WorkspacePurgeMarker,
    utcnow,
)
from app.publication import AgentRelease, snapshot_digest
from app.seed import DEMO_WORKSPACE_ID
from app.services import agent_snapshot

ACME_WORKSPACE_ID = "ws_acme"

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


PHRASE = "Quokka8472zebra"
PHRASE_TEXT = (
    f"Revocation canary {PHRASE}. The {PHRASE} refund policy is private to this "
    "workspace and must disappear from every retrieval path after a knowledge purge."
)
ACME_TEXT = "AcmeSecret9753lynx must survive another workspace's purge."


def _purge_knowledge_scope(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/data/purge",
        json={"scope": "knowledge", "confirmation": "PURGE Inni's workspace"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _hits_text(response) -> str:
    return " ".join(hit.text for hit in response.results)


def _seed_acme_knowledge(engine) -> None:
    """Create an untouched second-workspace document, version, release and session."""

    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(
            Agent(id="agent_acme_keep", workspace_id=ACME_WORKSPACE_ID, name="Acme Keep")
        )
        session.add(
            KnowledgeDocument(
                id="doc_acme_keep",
                workspace_id=ACME_WORKSPACE_ID,
                name="Acme Keep",
                content=ACME_TEXT,
                size_bytes=len(ACME_TEXT.encode("utf-8")),
                chunks_count=1,
                tokens_count=6,
                status="indexed",
            )
        )
        session.add(
            KnowledgeIndexVersion(
                id="kiv_acme_keep",
                workspace_id=ACME_WORKSPACE_ID,
                status="ready",
                provider="lexical",
                model="lexical",
                dimensions=768,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        session.add(
            KnowledgeIndexDocument(
                id="kid_acme_keep",
                workspace_id=ACME_WORKSPACE_ID,
                version_id="kiv_acme_keep",
                source_document_id="doc_acme_keep",
                name="Acme Keep",
                chunks_count=1,
            )
        )
        session.add(
            KnowledgeIndexChunk(
                workspace_id=ACME_WORKSPACE_ID,
                version_id="kiv_acme_keep",
                index_document_id="kid_acme_keep",
                source_document_id="doc_acme_keep",
                ordinal=0,
                text=ACME_TEXT,
                tokens=6,
            )
        )
        session.add(
            AgentRelease(
                id="rel_acme_keep",
                workspace_id=ACME_WORKSPACE_ID,
                agent_id="agent_acme_keep",
                label="Acme keep",
                digest="0" * 64,
                knowledge_index_version_id="kiv_acme_keep",
                snapshot={
                    "schema": 2,
                    "knowledge_index_version_id": "kiv_acme_keep",
                    "documents": [{"name": "Acme Keep"}],
                    "chunks": [{"text": ACME_TEXT}],
                    "agent": {"name": "Acme Keep"},
                    "providers": {"llm": None, "speech": None},
                    "tools": [],
                },
                created_by="usr_inni",
                created_at=utcnow(),
            )
        )
        session.commit()


def test_purge_revokes_knowledge_across_draft_releases_and_sessions(
    client: TestClient, engine
) -> None:
    _attach_llm_connection(client)
    _create_document(client, PHRASE_TEXT)
    assert _run_document_jobs(engine)[0]["status"] == "completed"
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version1 = _active_version(engine)

    # Older release pinned to version1; a session opened before the purge.
    release1 = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "older"})
    assert release1.status_code == 201, release1.text
    release1_id = release1.json()["id"]
    assert release1.json()["knowledge_index_version_id"] == version1.id

    started_before = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert started_before.status_code == 201, started_before.text
    session1_id = started_before.json()["id"]

    # Newer, current release pinned to version2.
    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version2 = _active_version(engine)
    assert version2.id != version1.id
    release2 = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "current"})
    assert release2.status_code == 201, release2.text
    release2_id = release2.json()["id"]
    assert release2.json()["knowledge_index_version_id"] == version2.id

    _seed_acme_knowledge(engine)

    # Baseline: the phrase is retrievable through every path before the purge.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        release1_row = session.get(AgentRelease, release1_id)
        session1_row = session.get(RuntimeSession, session1_id)
        assert release1_row is not None and session1_row is not None
        pre_release1 = copy.deepcopy(release1_row.snapshot)
        pre_session1 = copy.deepcopy(session1_row.execution_snapshot)
        assert session1_row.knowledge_index_version_id == version1.id

        assert PHRASE in _hits_text(search_knowledge(session, PHRASE))
        with execution_config(pre_release1):
            assert PHRASE in _hits_text(search_knowledge(session, PHRASE))
        with execution_config(pre_session1):
            assert PHRASE in _hits_text(search_knowledge(session, PHRASE))

    body = _purge_knowledge_scope(client)
    assert body["deleted"]["knowledge_index_versions"] >= 2
    assert body["deleted"]["knowledge_index_chunks"] >= 1
    assert body["deleted"]["knowledge_index_documents"] >= 1
    assert body["deleted"]["knowledge_documents"] >= 1

    # Start sessions from the sanitized current and older releases after purge.
    current_started = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": AGENT, "release_id": release2_id, "preview": True},
    )
    assert current_started.status_code == 201, current_started.text
    older_started = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": AGENT, "release_id": release1_id, "preview": True},
    )
    assert older_started.status_code == 201, older_started.text

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        # No stored index material remains.
        assert session.exec(select(KnowledgeIndexChunk)).all() == []
        assert session.exec(select(KnowledgeIndexDocument)).all() == []
        assert session.exec(select(KnowledgeIndexVersion)).all() == []
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index is not None
        assert index.active_version_id is None
        assert index.building_job_id is None
        assert index.active_version_stale is True
        assert index.rebuild_requested is False

        # Frozen releases are sanitized, digest-consistent, config preserved.
        for release in session.exec(select(AgentRelease)).all():
            frozen = json.dumps(release.snapshot)
            assert PHRASE not in frozen
            assert "chunks" not in release.snapshot
            assert "documents" not in release.snapshot
            assert "knowledge_index" not in release.snapshot
            assert "knowledge_index_version_id" not in release.snapshot
            assert release.knowledge_index_version_id is None
            assert release.digest == snapshot_digest(release.snapshot)
            assert release.snapshot.get("agent")
            assert release.snapshot.get("providers") is not None
            assert "tools" in release.snapshot

        # Existing session snapshots are sanitized and retrieve nothing.
        session1_row = session.get(RuntimeSession, session1_id)
        assert session1_row is not None
        assert PHRASE not in json.dumps(session1_row.execution_snapshot)
        assert "chunks" not in session1_row.execution_snapshot
        assert session1_row.knowledge_index_version_id is None

        # (a) draft search
        assert search_knowledge(session, PHRASE).results == []
        # (d) the pre-purge session snapshot (still unsanitized) is revoked too
        with execution_config(pre_session1):
            assert search_knowledge(session, PHRASE).results == []
        # legacy schema-1 inline knowledge is not served once a boundary exists
        agent = session.get(Agent, AGENT)
        assert agent is not None
        with execution_config(_legacy_schema1_snapshot(agent)):
            legacy = search_knowledge(session, "legacy zephyr refunds", agent_id=AGENT)
            assert legacy.results == []

        # (b)/(c) sessions started from the sanitized current/older releases
        for started in (current_started, older_started):
            runtime = session.get(RuntimeSession, started.json()["id"])
            assert runtime is not None
            assert runtime.knowledge_index_version_id is None
            assert PHRASE not in json.dumps(runtime.execution_snapshot)
            with execution_config(runtime.execution_snapshot):
                assert search_knowledge(session, PHRASE, agent_id=AGENT).results == []

    # Cross-workspace isolation: the second workspace is untouched.
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        assert session.get(KnowledgeDocument, "doc_acme_keep") is not None
        assert session.get(KnowledgeIndexVersion, "kiv_acme_keep") is not None
        assert len(session.exec(select(KnowledgeIndexChunk)).all()) == 1
        acme_release = session.get(AgentRelease, "rel_acme_keep")
        assert acme_release is not None
        assert acme_release.knowledge_index_version_id == "kiv_acme_keep"
        assert ACME_TEXT in json.dumps(acme_release.snapshot)
        assert session.get(WorkspacePurgeMarker, ACME_WORKSPACE_ID) is None


def test_purge_marks_revocation_boundary_and_allows_new_knowledge(
    client: TestClient, engine
) -> None:
    _create_document(client, PHRASE_TEXT)
    _run_document_jobs(engine)
    _run_index_jobs(engine)

    _purge_knowledge_scope(client)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        marker = session.get(WorkspacePurgeMarker, DEMO_WORKSPACE_ID)
        assert marker is not None
        assert marker.knowledge_revoked_at is not None

    new_document_id = _create_document(
        client,
        "NarwhalPIN3141zebra is the new post-purge knowledge that must be found.",
    )
    assert new_document_id
    assert _run_document_jobs(engine)[0]["status"] == "completed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        results = search_knowledge(session, "NarwhalPIN3141zebra")
        assert results.results
        assert "NarwhalPIN3141zebra" in _hits_text(results)
        # The revoked pre-purge phrase stays gone.
        assert search_knowledge(session, PHRASE).results == []
