import subprocess
import sys
from datetime import UTC, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.core.config import get_settings
from app.core.db import TenantSession
from app.embeddings import EmbeddingDimensionMismatchError, EmbeddingProviderError
from app.ingestion import IngestionError
from app.knowledge import IndexBuild, NoIndexableTextError, build_index
from app.knowledge_jobs import (
    claim_job,
    cleanup_jobs,
    process_job,
    recover_jobs,
    retry_job,
)
from app.models import KnowledgeChunk, KnowledgeDocument, KnowledgeJob, utcnow
from app.storage import StorageError, get_storage

DEMO_WORKSPACE_ID = "ws_demo"
OWNER_EMAIL = "inni@oneonelabs.dev"
TEST_PASSWORD = "Test-Password-123"


def test_celery_worker_loads_the_knowledge_task_in_a_fresh_process():
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.celery_app import celery_app; "
                "celery_app.loader.import_default_modules(); "
                "assert 'oneone.knowledge.process_job' in celery_app.tasks"
            ),
        ],
        check=True,
        capture_output=True,
        timeout=15,
    )


def read_job(engine, job_id: str) -> KnowledgeJob | None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return session.get(KnowledgeJob, job_id)


def read_document(engine, document_id: str) -> KnowledgeDocument | None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return session.get(KnowledgeDocument, document_id)


def chunk_count(engine, document_id: str) -> int:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return len(
            session.exec(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id)
            ).all()
        )


def simple_build(text: str) -> IndexBuild:
    return IndexBuild(text=text, pieces=[text], vectors=[None], tokens=[1])


def create_text_document(client: TestClient, content: str = "Indexable source text.") -> dict:
    response = client.post(
        "/api/v1/knowledge/documents",
        json={"name": "Job source", "type": "Text", "content": content},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _client_for(engine):
    from app.core.db import get_session
    from app.main import create_app

    app = create_app(init_storage=False, engine=engine)

    def override_session():
        with TenantSession(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    return app


def test_job_survives_api_restart(engine) -> None:
    first_app = _client_for(engine)
    with TestClient(first_app) as first:
        login = first.post(
            "/api/v1/auth/login",
            json={"email": OWNER_EMAIL, "password": TEST_PASSWORD},
        )
        assert login.status_code == 200
        created = create_text_document(first)
        job_id = created["job"]["id"]
        document_id = created["document"]["id"]

    # A fresh API process sees the committed job and can still process it.
    second_app = _client_for(engine)
    with TestClient(second_app) as second:
        login = second.post(
            "/api/v1/auth/login",
            json={"email": OWNER_EMAIL, "password": TEST_PASSWORD},
        )
        assert login.status_code == 200
        job = second.get(f"/api/v1/knowledge/jobs/{job_id}")
        assert job.status_code == 200
        assert job.json()["status"] == "queued"

    assert process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)["status"] == "completed"
    with TestClient(second_app) as third:
        login = third.post(
            "/api/v1/auth/login",
            json={"email": OWNER_EMAIL, "password": TEST_PASSWORD},
        )
        assert login.status_code == 200
        detail = third.get(f"/api/v1/knowledge/documents/{document_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "indexed"


def test_broker_publish_failure_is_recovered(client: TestClient, engine, monkeypatch) -> None:
    from app.api.routes import knowledge as knowledge_routes

    monkeypatch.setattr(knowledge_routes, "publish_job", lambda *_: False)
    body = create_text_document(client)
    job_id = body["job"]["id"]
    assert read_job(engine, job_id).dispatched_at is None

    published: list[tuple[str, str]] = []

    def publisher(job_id_value: str, workspace_id: str) -> bool:
        published.append((job_id_value, workspace_id))
        return True

    counts = recover_jobs(engine, publish=publisher)
    assert counts["published"] == 1
    assert counts["publish_failed"] == 0
    assert published == [(job_id, DEMO_WORKSPACE_ID)]
    assert read_job(engine, job_id).dispatched_at is not None

    assert process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)["status"] == "completed"


def test_queue_message_contains_only_job_and_workspace(monkeypatch) -> None:
    monkeypatch.setenv("ONEONE_REDIS_URL", "redis://localhost:6379/0")
    get_settings.cache_clear()
    calls: list[tuple[tuple, dict]] = []

    from app import knowledge_queue

    monkeypatch.setattr(
        "app.celery_app.celery_app.send_task",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    assert knowledge_queue.publish_job("job_abc", "ws_abc") is True
    assert calls
    args, kwargs = calls[0]
    assert args == ("oneone.knowledge.process_job",)
    assert kwargs["args"] == ["job_abc", "ws_abc"]
    assert kwargs["queue"] == "knowledge"


def test_worker_loss_requeues_expired_lease(client: TestClient, engine) -> None:
    body = create_text_document(client)
    job_id = body["job"]["id"]
    now = utcnow()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        token = claim_job(
            session,
            job_id=job_id,
            workspace_id=DEMO_WORKSPACE_ID,
            worker_id="worker-a",
            now=now,
        )
    assert token

    # A duplicate message while the lease is live must not run the work twice.
    duplicate = process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    assert duplicate["reason"] == "not_claimed"

    future = now + timedelta(seconds=301)
    counts = recover_jobs(engine, now=future, publish=lambda *_: True)
    assert counts["abandoned"] == 1
    assert counts["requeued"] == 1
    assert counts["published"] == 1

    assert (
        process_job(job_id, DEMO_WORKSPACE_ID, engine=engine, now=future)["status"] == "completed"
    )
    job = read_job(engine, job_id)
    assert job is not None
    assert job.status == "completed"
    assert job.attempts == 2


def test_repeated_delivery_installs_one_index(client: TestClient, engine) -> None:
    body = create_text_document(client)
    job_id = body["job"]["id"]
    document_id = body["document"]["id"]

    assert process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)["status"] == "completed"
    first_count = chunk_count(engine, document_id)
    assert first_count >= 1

    again = process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    assert again["status"] == "completed"
    assert again["reason"] == "terminal"
    assert chunk_count(engine, document_id) == first_count


def test_transient_provider_failure_retries_with_backoff(client: TestClient, engine) -> None:
    body = create_text_document(client)
    job_id = body["job"]["id"]
    base = utcnow()
    calls = {"count": 0}

    def builder(text: str) -> IndexBuild:
        calls["count"] += 1
        if calls["count"] == 1:
            raise EmbeddingProviderError("provider unavailable")
        return simple_build(text)

    first = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        index_builder=builder,
        now=base,
    )
    assert first["status"] == "queued"
    job = read_job(engine, job_id)
    assert job is not None
    assert job.attempts == 1
    assert job.error == "The embedding provider is temporarily unavailable"
    available_at = job.available_at
    if available_at.tzinfo is None:
        available_at = available_at.replace(tzinfo=UTC)
    assert available_at > base

    # Before the backoff expires the same delivery is a no-op.
    early = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        index_builder=builder,
        now=base,
    )
    assert early["reason"] == "not_claimed"

    completed = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        index_builder=builder,
        now=base + timedelta(minutes=5),
    )
    assert completed["status"] == "completed"


def test_permanent_failure_marks_document_and_retry_succeeds(client: TestClient, engine) -> None:
    body = create_text_document(client)
    job_id = body["job"]["id"]
    document_id = body["document"]["id"]

    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        index_builder=lambda _text: (_ for _ in ()).throw(
            IngestionError("The source is malformed")
        ),
    )
    assert result["status"] == "failed"
    assert result["reason"] == "permanent_error"
    job = read_job(engine, job_id)
    assert job is not None
    assert job.attempts == 1
    assert job.error == "The source is malformed"
    assert read_document(engine, document_id).status == "failed"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        retried = retry_job(session, job_id=job_id)
        retried_id = retried.id
    assert retried_id != job_id
    assert process_job(retried_id, DEMO_WORKSPACE_ID, engine=engine)["status"] == "completed"
    assert read_document(engine, document_id).status == "indexed"


def test_stale_revision_rejects_old_completion(client: TestClient, engine) -> None:
    reindexed = client.post("/api/v1/knowledge/documents/doc_cancellation/reindex")
    assert reindexed.status_code == 202
    old_job = reindexed.json()["job"]["id"]

    patched = client.patch(
        "/api/v1/knowledge/documents/doc_cancellation",
        json={"content": "New cancellation text with parking and spa details."},
    )
    assert patched.status_code == 202
    new_job = patched.json()["job"]["id"]
    assert new_job != old_job

    stale = process_job(old_job, DEMO_WORKSPACE_ID, engine=engine)
    assert stale["status"] == "stale"
    old = read_job(engine, old_job)
    assert old is not None
    assert old.status == "failed"
    assert "Superseded" in old.error
    document = read_document(engine, "doc_cancellation")
    assert "48 hours" in document.content
    assert document.status == "indexed"

    completed = process_job(new_job, DEMO_WORKSPACE_ID, engine=engine)
    assert completed["status"] == "completed"
    document = read_document(engine, "doc_cancellation")
    assert "New cancellation text" in document.content


def test_failed_rebuild_preserves_prior_index(client: TestClient, engine) -> None:
    before = read_document(engine, "doc_cancellation")
    before_chunks = chunk_count(engine, "doc_cancellation")
    reindexed = client.post("/api/v1/knowledge/documents/doc_cancellation/reindex")
    assert reindexed.status_code == 202
    job_id = reindexed.json()["job"]["id"]

    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        index_builder=lambda _text: (_ for _ in ()).throw(
            IngestionError("The rebuild input is malformed")
        ),
    )
    assert result["status"] == "failed"
    after = read_document(engine, "doc_cancellation")
    assert after.status == "indexed"
    assert after.content == before.content
    assert after.chunks_count == before_chunks
    assert chunk_count(engine, "doc_cancellation") == before_chunks

    found = client.post("/api/v1/knowledge/search", json={"query": "cancellation fee 48 hours"})
    assert found.status_code == 200
    assert found.json()["results"]


def test_reverting_to_installed_text_supersedes_a_pending_edit(client, engine):
    original = read_document(engine, "doc_cancellation").content
    pending = client.patch(
        "/api/v1/knowledge/documents/doc_cancellation", json={"content": "Pending replacement"}
    ).json()
    reverted = client.patch(
        "/api/v1/knowledge/documents/doc_cancellation", json={"content": original}
    ).json()
    assert reverted["job"] is not None
    assert process_job(pending["job"]["id"], DEMO_WORKSPACE_ID, engine=engine)["status"] == "stale"
    assert (
        process_job(reverted["job"]["id"], DEMO_WORKSPACE_ID, engine=engine)["status"]
        == "completed"
    )
    assert read_document(engine, "doc_cancellation").content == original


def test_dimension_mismatch_is_permanent(client: TestClient, engine, monkeypatch) -> None:
    monkeypatch.setenv("ONEONE_EMBEDDING_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("ONEONE_EMBEDDING_MODEL", "test-model")
    monkeypatch.setenv("ONEONE_EMBEDDING_DIMENSIONS", "512")
    get_settings.cache_clear()

    with pytest.raises(EmbeddingDimensionMismatchError):
        build_index("Some text that would otherwise be indexed.")

    body = create_text_document(client)
    job_id = body["job"]["id"]
    result = process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    assert result["status"] == "failed"
    assert result["reason"] == "permanent_error"
    job = read_job(engine, job_id)
    assert job is not None
    assert job.attempts == 1
    assert "dimension" in job.error.lower()


def test_failed_upload_retains_source_for_retry(client: TestClient, engine) -> None:
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("broken.pdf", b"%PDF-1.4 not really a pdf", "application/pdf")},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    job_id = body["job"]["id"]
    document_id = body["document"]["id"]

    result = process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    assert result["status"] == "failed"
    job = read_job(engine, job_id)
    assert job is not None
    assert job.source_path
    source_path = job.source_path
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)

    retried = client.post(f"/api/v1/knowledge/jobs/{job_id}/retry")
    assert retried.status_code == 202, retried.text
    new_job = read_job(engine, retried.json()["job"]["id"])
    assert new_job.source_path == source_path
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)

    deleted = client.delete(f"/api/v1/knowledge/documents/{document_id}")
    assert deleted.status_code == 204
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)


def test_cleanup_removes_terminal_jobs_and_sources(client: TestClient, engine) -> None:
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("broken.pdf", b"%PDF-1.4 not really a pdf", "application/pdf")},
    )
    assert response.status_code == 202
    job_id = response.json()["job"]["id"]
    process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    job = read_job(engine, job_id)
    assert job is not None and job.source_path
    source_path = job.source_path
    old = utcnow() - timedelta(days=40)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        stored = session.get(KnowledgeJob, job_id)
        stored.updated_at = old
        session.add(stored)
        session.commit()

    counts = cleanup_jobs(
        engine,
        now=utcnow(),
        retention_days=30,
    )
    assert counts["jobs"] == 1
    assert counts["sources"] == 1
    assert read_job(engine, job_id) is None
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)


def test_empty_source_fails_without_retry(client, engine):
    body = create_text_document(client, content="   ")
    result = process_job(body["job"]["id"], DEMO_WORKSPACE_ID, engine=engine)
    assert result["status"] == "failed"
    assert read_job(engine, body["job"]["id"]).attempts == 1


def test_retention_does_not_delete_an_active_retrys_source(client, engine):
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("broken.pdf", b"%PDF broken", "application/pdf")},
    )
    job_id = response.json()["job"]["id"]
    process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    original = read_job(engine, job_id)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        old = session.get(KnowledgeJob, job_id)
        old.updated_at = utcnow() - timedelta(days=40)
        session.add(old)
        session.commit()
        retried = retry_job(session, job_id=job_id)
        retry_id = retried.id
    counts = cleanup_jobs(engine, retention_days=30)
    assert counts["jobs"] == 1 and counts["sources"] == 0
    assert get_storage().exists(DEMO_WORKSPACE_ID, original.source_path)
    assert (
        process_job(
            retry_id,
            DEMO_WORKSPACE_ID,
            engine=engine,
            index_builder=simple_build,
        )["status"]
        == "failed"
    )  # Malformed PDF remains available to the retry.
    assert read_job(engine, retry_id).source_path == original.source_path


def test_cleanup_failure_keeps_source_reference_for_retry(client, engine, monkeypatch):
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("broken.pdf", b"%PDF broken", "application/pdf")},
    )
    job_id = response.json()["job"]["id"]
    process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    storage = get_storage()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(KnowledgeJob, job_id)
        job.updated_at = utcnow() - timedelta(days=40)
        session.add(job)
        session.commit()

    def fail_delete(*_):
        raise StorageError("simulated disk failure")

    monkeypatch.setattr(storage, "delete", fail_delete)
    assert cleanup_jobs(engine, storage=storage)["jobs"] == 0
    assert read_job(engine, job_id).source_path
    document_id = response.json()["document"]["id"]
    assert client.delete(f"/api/v1/knowledge/documents/{document_id}").status_code == 503
    assert read_document(engine, document_id) is not None


def test_stale_failure_cannot_mark_new_revision_failed(client, engine):
    body = create_text_document(client)
    document_id = body["document"]["id"]

    def old_builder(text):
        changed = client.patch(
            f"/api/v1/knowledge/documents/{document_id}", json={"content": "New source"}
        )
        assert changed.status_code == 202
        raise NoIndexableTextError("Old source failed")

    process_job(body["job"]["id"], DEMO_WORKSPACE_ID, engine=engine, index_builder=old_builder)
    assert read_document(engine, document_id).status == "processing"


def test_knowledge_purge_cleans_jobs_and_uploads(client, engine):
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("source.txt", b"Private source", "text/plain")},
    )
    job = read_job(engine, response.json()["job"]["id"])
    result = client.post(
        "/api/v1/data/purge", json={"scope": "knowledge", "confirmation": "Inni's workspace"}
    )
    assert result.status_code == 200, result.text
    assert read_job(engine, job.id) is None
    assert not get_storage().exists(DEMO_WORKSPACE_ID, job.source_path)
