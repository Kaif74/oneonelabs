"""Immutable knowledge index versions, pinning and retention."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.core.config import get_settings
from app.core.db import TenantSession
from app.embeddings import (
    EmbeddingDimensionMismatchError,
    EmbeddingProviderError,
    clear_embedding_cache,
    current_embedding_identity,
)
from app.execution_config import execution_config
from app.knowledge import IndexBuild, search_knowledge
from app.knowledge_indexes import (
    activate_version,
    cleanup_versions,
    process_index_job,
    recover_index_jobs,
    request_index_build,
    touch_index,
    version_references,
)
from app.knowledge_jobs import process_job
from app.models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexChunk,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    KnowledgeJob,
    RuntimeSession,
    WorkspacePurgeMarker,
    utcnow,
)
from app.seed import DEMO_WORKSPACE_ID

ACME_WORKSPACE_ID = "ws_acme"
AGENT = "hotel-reservation-agent"
TEXT = (
    "Zephyr support policy. Zephyr refunds are processed within five business days. "
    "Zephyr cancellations are free up to forty-eight hours before arrival."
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


def _create_document(client: TestClient, content: str = TEXT) -> str:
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


def test_build_creates_ready_workspace_version(client: TestClient, engine) -> None:
    document_id = _create_document(client)
    assert _run_document_jobs(engine)[0]["status"] == "completed"
    assert _run_index_jobs(engine)[0]["status"] == "completed"

    listed = client.get("/api/v1/knowledge/indexes")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["active_version_id"]
    assert body["active_version_stale"] is False
    version = body["versions"][0]
    assert version["status"] == "ready"
    assert version["active"] is True
    assert version["provider"] == "lexical"
    assert version["dimensions"] == 768
    assert version["document_count"] == 5
    assert version["chunk_count"] >= 1
    assert version["chunking"]["chunker"] == "oneone-unicode-v1"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        chunks = session.exec(
            select(KnowledgeIndexChunk).where(
                KnowledgeIndexChunk.source_document_id == document_id
            )
        ).all()
        assert chunks and "Zephyr" in chunks[0].text
        assert all(chunk.embedding is None for chunk in chunks)


def test_repeated_index_delivery_is_idempotent(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    job_id = _queued_index_jobs(engine)[0]
    assert process_index_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, publish=lambda *_: True
    )["status"] == "completed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        before = len(
            session.exec(select(KnowledgeIndexChunk)).all()
        )
    repeated = process_index_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, publish=lambda *_: True
    )
    assert repeated["status"] == "completed" and repeated["reason"] == "terminal"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        after = len(session.exec(select(KnowledgeIndexChunk)).all())
    assert before == after


def test_failed_rebuild_retains_previous_ready_version(
    client: TestClient, engine, monkeypatch
) -> None:
    document_id = _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    first = _active_version(engine)

    patched = client.patch(
        f"/api/v1/knowledge/documents/{document_id}",
        json={"content": TEXT + " Updated zephyr guidance."},
    )
    assert patched.status_code == 202, patched.text
    _run_document_jobs(engine)

    import app.knowledge_indexes as indexes

    def fail_copy(*_args, **_kwargs):
        raise EmbeddingDimensionMismatchError("forced dimension mismatch")

    monkeypatch.setattr(indexes, "_copy_version", fail_copy)
    result = _run_index_jobs(engine)[0]
    assert result["status"] == "failed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index.active_version_id == first.id
        failed = session.exec(
            select(KnowledgeIndexVersion).where(
                KnowledgeIndexVersion.id != first.id
            )
        ).one()
        assert failed.status == "failed"
        assert "forced dimension mismatch" in failed.failure_reason
        assert not session.exec(
            select(KnowledgeIndexChunk).where(
                KnowledgeIndexChunk.version_id == failed.id
            )
        ).all()

    monkeypatch.undo()
    rebuilt = client.post("/api/v1/knowledge/indexes/build", json={"reason": "retry"})
    assert rebuilt.status_code == 202, rebuilt.text
    _run_index_jobs(engine)
    second = _active_version(engine)
    assert second.id != first.id
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        retained = session.get(KnowledgeIndexVersion, first.id)
        assert retained is not None and retained.status == "ready"


def test_concurrent_source_change_rejects_activation(
    client: TestClient, engine, monkeypatch
) -> None:
    document_id = _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    first = _active_version(engine)

    client.patch(
        f"/api/v1/knowledge/documents/{document_id}",
        json={"content": TEXT + " Concurrent edit."},
    )
    _run_document_jobs(engine)

    import app.knowledge_indexes as indexes

    original = indexes._copy_version

    def copy_then_touch(*args, **kwargs):
        manifest = original(*args, **kwargs)
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            touch_index(session, DEMO_WORKSPACE_ID)
            session.commit()
        return manifest

    monkeypatch.setattr(indexes, "_copy_version", copy_then_touch)
    result = _run_index_jobs(engine)[0]
    assert result["status"] == "stale"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index.active_version_id == first.id
        assert index.active_version_stale is True
        rejected = session.exec(
            select(KnowledgeIndexVersion).where(
                KnowledgeIndexVersion.id != first.id
            )
        ).one()
        assert rejected.status == "failed"
        assert "Sources changed" in rejected.failure_reason


def test_activate_rejects_stale_version(
    client: TestClient, engine
) -> None:
    document_id = _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    version = _active_version(engine)

    patched = client.patch(
        f"/api/v1/knowledge/documents/{document_id}",
        json={"content": TEXT + " Changed after the version was built."},
    )
    assert patched.status_code == 202, patched.text
    _run_document_jobs(engine)

    response = client.post(f"/api/v1/knowledge/indexes/{version.id}/activate")
    assert response.status_code == 409, response.text
    assert "changed" in response.json()["detail"].lower()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index.active_version_id == version.id


def test_permanent_failure_with_pending_rebuild_queues_replacement(
    client: TestClient, engine, monkeypatch
) -> None:
    document_id = _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    first = _active_version(engine)

    assert (
        client.patch(
            f"/api/v1/knowledge/documents/{document_id}",
            json={"content": TEXT + " Second revision."},
        ).status_code
        == 202
    )
    _run_document_jobs(engine)
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    second = _active_version(engine)
    assert second.id != first.id

    assert (
        client.patch(
            f"/api/v1/knowledge/documents/{document_id}",
            json={"content": TEXT + " Third revision."},
        ).status_code
        == 202
    )
    _run_document_jobs(engine)

    import app.knowledge_indexes as indexes

    def fail_while_rebuild_requested(*_args, **_kwargs):
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            request_index_build(
                session,
                workspace_id=DEMO_WORKSPACE_ID,
                reason="concurrent_change",
                now=utcnow(),
            )
            session.commit()
        raise EmbeddingDimensionMismatchError("permanent build failure")

    monkeypatch.setattr(indexes, "_copy_version", fail_while_rebuild_requested)
    failed = _run_index_jobs(engine)
    assert failed[0]["status"] == "failed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index.active_version_id == second.id
        queued = session.exec(
            select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
        ).all()
        assert len(queued) == 1
        replacement_id = queued[0].id

    monkeypatch.undo()
    assert process_index_job(
        replacement_id, DEMO_WORKSPACE_ID, engine=engine, publish=lambda *_: True
    )["status"] == "completed"
    third = _active_version(engine)
    assert third.id not in {first.id, second.id}


def test_embedding_identity_mismatch_fails_explicitly(
    client: TestClient, engine, monkeypatch
) -> None:
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "endpoint")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "https://embeddings.example/v1")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "model-b")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL_REVISION", "revision-b")
    get_settings.cache_clear()
    clear_embedding_cache()

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        document = session.get(KnowledgeDocument, "doc_cancellation")
        assert document is not None
        chunk = session.exec(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
        ).first()
        assert chunk is not None
        document.embedding_identity = {
            "provider": "endpoint",
            "model": "model-a",
            "revision": "revision-a",
            "dimensions": 768,
        }
        chunk.embedding = [0.01] * 768
        session.add(document)
        session.add(chunk)
        touch_index(session, DEMO_WORKSPACE_ID)
        session.commit()

    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    result = _run_index_jobs(engine)[0]
    assert result["status"] == "failed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        iteration = session.exec(select(KnowledgeIndexVersion)).one()
        assert iteration.status == "failed"
        assert "mismatch" in iteration.failure_reason.lower()
        assert "model-a" in iteration.failure_reason


def test_publish_and_preview_pin_ready_version(client: TestClient, engine) -> None:
    document_id = _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    version = _active_version(engine)
    _attach_llm_connection(client)

    published = client.post(f"/api/v1/agents/{AGENT}/publish", json={"label": "Indexed"})
    assert published.status_code == 201, published.text
    assert published.json()["knowledge_index_version_id"] == version.id

    preview = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert preview.status_code == 201, preview.text
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, preview.json()["id"])
        assert runtime is not None
        assert runtime.knowledge_index_version_id == version.id
        assert runtime.execution_snapshot["schema"] == 2
        assert runtime.execution_snapshot["knowledge_index_version_id"] == version.id
        assert "chunks" not in runtime.execution_snapshot
        with execution_config(runtime.execution_snapshot):
            result = search_knowledge(session, "zephyr refunds", agent_id=AGENT, top_k=3)
        assert result.knowledge_index_version_id == version.id
        assert result.results and "Zephyr" in result.results[0].text

    # A live deletion leaves the pinned version intact, but blocks new releases
    # until a fresh version replaces the stale active pointer.
    moved = client.delete(f"/api/v1/knowledge/documents/{document_id}")
    assert moved.status_code == 204, moved.text
    assert client.post(f"/api/v1/agents/{AGENT}/publish", json={}).status_code == 409

    draft = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert draft.status_code == 201, draft.text
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, draft.json()["id"])
        assert runtime is not None
        assert runtime.knowledge_index_version_id is None
        assert runtime.execution_snapshot["schema"] == 1


def test_referenced_version_cannot_be_deleted(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    version = _active_version(engine)
    _attach_llm_connection(client)
    client.post(f"/api/v1/agents/{AGENT}/publish", json={})

    active = client.delete(f"/api/v1/knowledge/indexes/{version.id}")
    assert active.status_code == 409
    assert "active" in active.json()["detail"].lower()

    # Build a second version, then try to delete the release-pinned one.
    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    _run_index_jobs(engine)
    removed = client.delete(f"/api/v1/knowledge/indexes/{version.id}")
    assert removed.status_code == 409
    assert "pinned" in removed.json()["detail"].lower()

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        references = version_references(session, version.id)
        assert references == {"releases": 1, "sessions": 0}


def test_retention_keeps_active_and_referenced_versions(
    client: TestClient, engine, monkeypatch
) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    active = _active_version(engine)
    _attach_llm_connection(client)
    client.post(f"/api/v1/agents/{AGENT}/publish", json={})

    import app.knowledge_indexes as indexes

    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202

    def fail_copy(*_args, **_kwargs):
        raise EmbeddingDimensionMismatchError("retention failure")

    monkeypatch.setattr(indexes, "_copy_version", fail_copy)
    _run_index_jobs(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        failed = session.exec(
            select(KnowledgeIndexVersion).where(
                KnowledgeIndexVersion.id != active.id
            )
        ).one()
        failed.updated_at = utcnow() - timedelta(days=90)
        session.add(failed)
        session.commit()
        failed_id = failed.id

    result = cleanup_versions(engine=engine, retention_days=30)
    assert result["deleted"] == 1
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(KnowledgeIndexVersion, failed_id) is None
        assert session.get(KnowledgeIndexVersion, active.id) is not None


def test_index_versions_are_workspace_scoped(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    version = _active_version(engine)

    switched = client.post(
        "/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID}
    )
    assert switched.status_code == 200, switched.text
    listed = client.get("/api/v1/knowledge/indexes").json()
    assert listed["active_version_id"] is None
    assert listed["versions"] == []
    assert client.get(f"/api/v1/knowledge/indexes/{version.id}").status_code in {404, 405}

    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        assert session.get(KnowledgeIndexVersion, version.id) is None
        assert session.exec(select(KnowledgeIndexVersion)).all() == []


def test_index_lifecycle_requires_admin(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)

    signed_in = client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@oneonelabs.dev", "password": "Test-Password-123"},
    )
    assert signed_in.status_code == 200, signed_in.text
    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 403
    version = _active_version(engine)
    assert client.delete(f"/api/v1/knowledge/indexes/{version.id}").status_code == 403
    assert client.get("/api/v1/knowledge/indexes").status_code == 200


def test_endpoint_identity_is_persisted_with_revision(
    client: TestClient, engine, monkeypatch
) -> None:
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "endpoint")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "https://embeddings.example/v1")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "model-a")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL_REVISION", "revision-a")
    get_settings.cache_clear()
    clear_embedding_cache()

    def fake_builder(text: str) -> IndexBuild:
        identity = current_embedding_identity()
        return IndexBuild(
            text=text,
            pieces=[text],
            vectors=[[0.02] * 768],
            tokens=[max(1, len(text) // 4)],
            identity=identity,
        )

    _create_document(client)
    assert _run_document_jobs(engine, index_builder=fake_builder)[0]["status"] == "completed"
    assert _run_index_jobs(engine)[0]["status"] == "completed"

    version = _active_version(engine)
    assert version.provider == "endpoint"
    assert version.model == "model-a"
    assert version.model_revision == "revision-a"
    assert version.dimensions == 768
    assert version.query_prefix == ""
    assert version.passage_prefix == ""
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        rows = session.exec(
            select(KnowledgeIndexChunk).where(
                KnowledgeIndexChunk.version_id == version.id
            )
        ).all()
        vectors = [row for row in rows if row.embedding is not None]
        assert len(vectors) == 1
        assert len(vectors[0].embedding) == 768


def test_worker_death_requeues_index_build(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    job_id = _queued_index_jobs(engine)[0]

    from app.knowledge_indexes import _claim_index_job, recover_index_jobs

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        token = _claim_index_job(
            session,
            job_id=job_id,
            workspace_id=DEMO_WORKSPACE_ID,
            worker_id="dead-worker",
            now=utcnow(),
        )
        assert token is not None
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(KnowledgeIndexJob, job_id)
        assert job is not None and job.status == "running"
        job.lease_expires_at = utcnow() - timedelta(seconds=1)
        session.add(job)
        session.commit()

    published: list[str] = []
    result = recover_index_jobs(
        engine=engine,
        publish=lambda job, _workspace: published.append(job) or True,
        grace_seconds=1,
    )
    assert result["recovered"] == 1
    assert job_id in published
    assert _run_index_jobs(
        engine, now=utcnow() + timedelta(seconds=10)
    )[0]["status"] == "completed"


def test_version_timestamps_are_serialized(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    body = client.get("/api/v1/knowledge/indexes").json()
    version = body["versions"][0]
    assert version["ready_at"] is not None
    created = datetime.fromisoformat(version["created_at"].replace("Z", "+00:00"))
    assert created.year >= 2026


def test_legacy_endpoint_keys_produce_vector_identity() -> None:
    from app.knowledge import _legacy_embedding_identity

    identity = _legacy_embedding_identity(
        {
            "embedding": {
                "embedding_base_url": "https://embeddings.example/v1",
                "embedding_model": "model-a",
                "embedding_dimensions": 768,
            }
        }
    )
    assert identity.provider == "endpoint"
    assert identity.has_vectors is True
    assert identity.dimensions == 768
    assert identity.endpoint == "https://embeddings.example/v1"


def test_legacy_vectors_without_identity_are_reembedded(
    client: TestClient, engine, monkeypatch
) -> None:
    monkeypatch.setenv("ONEONE_EMBEDDING_PROVIDER", "endpoint")
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "https://embeddings.example/v1")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "model-a")
    get_settings.cache_clear()
    clear_embedding_cache()

    def fake_embed(texts, *, kind, identity):
        return [[0.02] * 768 for _ in texts]

    monkeypatch.setattr("app.knowledge_indexes.embed_texts", fake_embed)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        document = session.get(KnowledgeDocument, "doc_cancellation")
        assert document is not None
        chunk = session.exec(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
        ).first()
        assert chunk is not None
        chunk.embedding = [0.5] * 768
        document.embedding_identity = None
        session.add(chunk)
        session.add(document)
        touch_index(session, DEMO_WORKSPACE_ID)
        session.commit()

    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    assert _run_index_jobs(engine)[0]["status"] == "completed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        document = session.get(KnowledgeDocument, "doc_cancellation")
        assert document is not None
        assert document.embedding_identity is not None
        assert document.embedding_identity.get("provider") == "endpoint"
        rows = session.exec(
            select(KnowledgeIndexChunk).where(
                KnowledgeIndexChunk.source_document_id == document.id
            )
        ).all()
        assert rows
        assert all(row.embedding is not None for row in rows)


def test_exhausted_transient_build_failure_requeues_replacement(
    client: TestClient, engine, monkeypatch
) -> None:
    monkeypatch.setenv("ONEONE_KNOWLEDGE_INDEX_BUILD_MAX_ATTEMPTS", "1")
    get_settings.cache_clear()
    _create_document(client)
    _run_document_jobs(engine)

    import app.knowledge_indexes as indexes

    def fail_copy(*_args, **_kwargs):
        raise EmbeddingProviderError("temporary provider outage")

    monkeypatch.setattr(indexes, "_copy_version", fail_copy)
    assert _run_index_jobs(engine)[0]["status"] == "failed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        queued = session.exec(
            select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
        ).all()
        assert len(queued) == 1
        assert queued[0].reason == "retry_after_failure"


def test_cleanup_retains_version_referenced_by_ended_session(
    client: TestClient, engine
) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    _run_index_jobs(engine)
    version_a = _active_version(engine)

    started = client.post(
        "/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": True}
    )
    assert started.status_code == 201, started.text
    session_id = started.json()["id"]

    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    version_b = _active_version(engine)
    assert version_b.id != version_a.id

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        runtime = session.get(RuntimeSession, session_id)
        assert runtime is not None
        assert runtime.knowledge_index_version_id == version_a.id
        runtime.status = "ended"
        session.add(runtime)
        old = session.get(KnowledgeIndexVersion, version_a.id)
        assert old is not None
        old.updated_at = utcnow() - timedelta(days=90)
        session.add(old)
        session.commit()

    result = cleanup_versions(engine=engine, retention_days=30)
    assert result["deleted"] == 0
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(KnowledgeIndexVersion, version_a.id) is not None


def test_recovery_fails_orphaned_queued_job(client: TestClient, engine) -> None:
    _create_document(client)
    _run_document_jobs(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.exec(
            select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
        ).one()
        orphan_id = job.id
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index is not None
        index.building_job_id = None
        session.add(index)
        session.commit()

    published: list[str] = []
    result = recover_index_jobs(
        engine=engine,
        publish=lambda job_id, _workspace: published.append(job_id) or True,
        grace_seconds=1,
    )
    assert published == []
    assert result["published"] == 0

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(KnowledgeIndexJob, orphan_id)
        assert job is not None and job.status == "failed"
        assert "Superseded" in job.error


PHRASE_TEXT = (
    "Zephyr revocation canary Quokka8472zebra must not republish after a purge."
)


def _record_revocation_boundary(engine, *, after_seconds: int = 5) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        marker = session.get(WorkspacePurgeMarker, DEMO_WORKSPACE_ID)
        if marker is None:
            marker = WorkspacePurgeMarker(workspace_id=DEMO_WORKSPACE_ID)
        marker.knowledge_revoked_at = utcnow() + timedelta(seconds=after_seconds)
        session.add(marker)
        session.commit()


def test_resumed_pre_purge_build_cannot_activate_or_republish(
    client: TestClient, engine
) -> None:
    _create_document(client, PHRASE_TEXT)
    _run_document_jobs(engine)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.exec(
            select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
        ).one()
        version = session.get(KnowledgeIndexVersion, job.version_id)
        assert version is not None
        job_id, version_id = job.id, version.id

    # A purge commits while the build is still queued, before it is finalized.
    _record_revocation_boundary(engine)

    result = process_index_job(
        job_id, DEMO_WORKSPACE_ID, engine=engine, publish=lambda *_: True
    )
    assert result["status"] == "revoked", result

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        version = session.get(KnowledgeIndexVersion, version_id)
        assert version is not None and version.status == "failed"
        assert "revoked" in version.failure_reason.lower()
        index = session.get(KnowledgeIndex, DEMO_WORKSPACE_ID)
        assert index is not None
        assert index.active_version_id is None
        assert index.building_job_id is None
        # No copied chunk text survives the rejected build.
        assert (
            session.exec(
                select(KnowledgeIndexChunk).where(
                    KnowledgeIndexChunk.version_id == version_id
                )
            ).all()
            == []
        )
        # No replacement build was queued to snapshot the revoked sources.
        assert (
            session.exec(
                select(KnowledgeIndexJob).where(KnowledgeIndexJob.status == "queued")
            ).all()
            == []
        )


def test_activate_rejects_pre_purge_version(client: TestClient, engine) -> None:
    _create_document(client, PHRASE_TEXT)
    _run_document_jobs(engine)
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    active = _active_version(engine)

    _record_revocation_boundary(engine)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        version = session.get(KnowledgeIndexVersion, active.id)
        assert version is not None
        with pytest.raises(ValueError, match="revoked"):
            activate_version(session, version=version)

    response = client.post(f"/api/v1/knowledge/indexes/{active.id}/activate")
    assert response.status_code == 409, response.text
    assert "revoked" in response.json()["detail"].lower()


def test_request_index_build_after_boundary_produces_fresh_ready_version(
    client: TestClient, engine
) -> None:
    _create_document(client, PHRASE_TEXT)
    _run_document_jobs(engine)
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    stale = _active_version(engine)

    _record_revocation_boundary(engine, after_seconds=-5)

    # A build requested after the purge snapshots no revoked material and still
    # works normally.
    assert client.post("/api/v1/knowledge/indexes/build", json={}).status_code == 202
    assert _run_index_jobs(engine)[0]["status"] == "completed"
    fresh = _active_version(engine)
    assert fresh.id != stale.id
    assert fresh.status == "ready"
