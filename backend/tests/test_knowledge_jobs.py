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
    create_job,
    delete_document_records,
    process_job,
    recover_jobs,
    retry_job,
    retry_source_cleanup,
    run_source_cleanups,
    source_cleanup_progress,
)
from app.models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeJob,
    KnowledgeSourceCleanup,
    utcnow,
)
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
        timeout=60,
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


def read_cleanup(engine, storage_key: str) -> KnowledgeSourceCleanup | None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return session.exec(
            select(KnowledgeSourceCleanup).where(
                KnowledgeSourceCleanup.storage_key == storage_key
            )
        ).first()


def cleanup_rows(engine) -> list[KnowledgeSourceCleanup]:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return session.exec(select(KnowledgeSourceCleanup)).all()


def upload_document(client: TestClient, name: str, data: bytes) -> dict:
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": (name, data, "text/plain")},
    )
    assert response.status_code == 202, response.text
    return response.json()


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
    # Deletion is durable: the bytes are removed only after the worker runs.
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    cleanup = read_cleanup(engine, source_path)
    assert cleanup is not None and cleanup.status == "pending"
    assert run_source_cleanups(engine)["completed"] == 1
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
    # The retention transaction schedules the deletion; the worker removes bytes.
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    assert run_source_cleanups(engine)["completed"] == 1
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


def test_cleanup_storage_failure_is_retried_by_the_worker(client, engine, monkeypatch):
    """A transient storage failure never blocks the durable purge; it retries."""

    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("broken.pdf", b"%PDF broken", "application/pdf")},
    )
    job_id = response.json()["job"]["id"]
    process_job(job_id, DEMO_WORKSPACE_ID, engine=engine)
    storage = get_storage()
    source_path = read_job(engine, job_id).source_path
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(KnowledgeJob, job_id)
        job.updated_at = utcnow() - timedelta(days=40)
        session.add(job)
        session.commit()

    real_delete = storage.delete
    calls = {"count": 0}

    def flaky_delete(workspace_id, key):
        calls["count"] += 1
        if calls["count"] == 1:
            raise StorageError("simulated disk failure")
        return real_delete(workspace_id, key)

    monkeypatch.setattr(storage, "delete", flaky_delete)
    # Retention still removes the job row and schedules the source cleanup.
    assert cleanup_jobs(engine, storage=storage)["jobs"] == 1
    assert read_job(engine, job_id) is None

    first = run_source_cleanups(engine, storage=storage)
    assert first["retried"] == 1
    assert first["completed"] == 0
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    assert read_cleanup(engine, source_path).status == "pending"

    later = run_source_cleanups(
        engine, storage=storage, now=utcnow() + timedelta(minutes=5)
    )
    assert later["completed"] == 1
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)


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
    body = upload_document(client, "source.txt", b"Private source")
    job = read_job(engine, body["job"]["id"])
    source_path = job.source_path
    result = client.post(
        "/api/v1/data/purge", json={"scope": "knowledge", "confirmation": "PURGE Inni's workspace"}
    )
    assert result.status_code == 200, result.text
    # Rows are gone immediately; the bytes wait for the durable worker.
    assert read_job(engine, job.id) is None
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    first = run_source_cleanups(engine)
    assert first["completed"] == 1
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    # The operation is idempotent and safe to run twice.
    assert run_source_cleanups(engine)["completed"] == 0


class FaultyDeleteStorage:
    """Storage wrapper whose delete fails for one key, like a partial outage."""

    def __init__(self, inner, fail_key: str) -> None:
        self._inner = inner
        self._fail_key = fail_key

    def save(self, workspace_id: str, data: bytes, *, suffix: str = "") -> str:
        return self._inner.save(workspace_id, data, suffix=suffix)

    def read(self, workspace_id: str, key: str) -> bytes:
        return self._inner.read(workspace_id, key)

    def delete(self, workspace_id: str, key: str) -> None:
        if key == self._fail_key:
            raise StorageError("simulated storage failure")
        self._inner.delete(workspace_id, key)

    def exists(self, workspace_id: str, key: str) -> bool:
        return self._inner.exists(workspace_id, key)


def test_delete_schedules_cleanup_and_survives_storage_failure(client, engine):
    first = upload_document(client, "first.txt", b"first source")
    second = upload_document(client, "second.txt", b"second source")
    first_path = read_job(engine, first["job"]["id"]).source_path
    second_path = read_job(engine, second["job"]["id"]).source_path

    # Row deletion never unlinks inside the transaction; both intents commit.
    first_document_id = first["document"]["id"]
    second_document_id = second["document"]["id"]
    assert client.delete(f"/api/v1/knowledge/documents/{first_document_id}").status_code == 204
    assert client.delete(f"/api/v1/knowledge/documents/{second_document_id}").status_code == 204
    assert len(cleanup_rows(engine)) == 2
    assert get_storage().exists(DEMO_WORKSPACE_ID, first_path)
    assert get_storage().exists(DEMO_WORKSPACE_ID, second_path)

    result = run_source_cleanups(engine, storage=FaultyDeleteStorage(get_storage(), second_path))
    assert result["completed"] == 1
    assert result["retried"] == 1

    # The first object is gone; the failing one is retained and retryable.
    assert not get_storage().exists(DEMO_WORKSPACE_ID, first_path)
    assert get_storage().exists(DEMO_WORKSPACE_ID, second_path)
    assert read_cleanup(engine, second_path).status == "pending"

    later = run_source_cleanups(
        engine, storage=get_storage(), now=utcnow() + timedelta(minutes=5)
    )
    assert later["completed"] == 1
    assert not get_storage().exists(DEMO_WORKSPACE_ID, second_path)
    assert read_cleanup(engine, second_path).status == "completed"


def test_cleanup_schedule_rolls_back_with_the_transaction(client, engine):
    body = upload_document(client, "rollback.txt", b"rollback source")
    document_id = body["document"]["id"]
    job_id = body["job"]["id"]
    source_path = read_job(engine, job_id).source_path

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        delete_document_records(session, session.get(KnowledgeDocument, document_id))
        session.rollback()

    # A rolled-back deletion preserves both the rows and the bytes.
    assert read_document(engine, document_id) is not None
    assert read_job(engine, job_id) is not None
    assert cleanup_rows(engine) == []
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)


def test_worker_restart_removes_a_committed_cleanup(client, engine):
    body = upload_document(client, "restart.txt", b"restart source")
    document_id = body["document"]["id"]
    source_path = read_job(engine, body["job"]["id"]).source_path

    # Commit the intent, then simulate a crash before any bytes are removed.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        delete_document_records(session, session.get(KnowledgeDocument, document_id))
        session.commit()

    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    # A fresh worker process (another call) drains the committed row.
    assert run_source_cleanups(engine)["completed"] == 1
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    assert read_cleanup(engine, source_path).status == "completed"


def test_worker_completes_after_unlink_before_acknowledgement(client, engine):
    body = upload_document(client, "crash.txt", b"crash source")
    document_id = body["document"]["id"]
    source_path = read_job(engine, body["job"]["id"]).source_path

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        delete_document_records(session, session.get(KnowledgeDocument, document_id))
        session.commit()

    # The worker unlinked the bytes but died before acknowledging the row.
    get_storage().delete(DEMO_WORKSPACE_ID, source_path)
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    assert read_cleanup(engine, source_path).status == "pending"

    result = run_source_cleanups(engine)
    assert result["completed"] == 1
    assert result["failed"] == 0
    assert read_cleanup(engine, source_path).status == "completed"


def test_shared_upload_reference_defers_cleanup(client, engine):
    body = upload_document(client, "shared.txt", b"shared source")
    source_path = read_job(engine, body["job"]["id"]).source_path

    # A second document owns a re-dispatched job that still needs the upload.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        shared = KnowledgeDocument(
            id="doc_shared_upload",
            name="Shared retry",
            type="Text",
            content="",
            status="processing",
            revision=1,
        )
        session.add(shared)
        session.flush()
        create_job(
            session,
            workspace_id=DEMO_WORKSPACE_ID,
            document_id=shared.id,
            operation="create",
            document_revision=shared.revision,
            source_kind="upload",
            source_path=source_path,
            source_name="shared.txt",
        )
        session.commit()

    # Deleting the first document must not remove a file another job may read.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        delete_document_records(session, session.get(KnowledgeDocument, body["document"]["id"]))
        session.commit()
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)
    assert read_cleanup(engine, source_path) is None

    # Once the last reference is gone the cleanup is scheduled and runs.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        delete_document_records(session, session.get(KnowledgeDocument, "doc_shared_upload"))
        session.commit()
    assert read_cleanup(engine, source_path).status == "pending"
    assert run_source_cleanups(engine)["completed"] == 1
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)


def test_cleanup_exhausts_retries_then_operator_retry(client, engine, monkeypatch):
    body = upload_document(client, "poison.txt", b"poison source")
    source_path = read_job(engine, body["job"]["id"]).source_path
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        delete_document_records(session, session.get(KnowledgeDocument, body["document"]["id"]))
        session.commit()

    storage = get_storage()

    def always_fail(workspace_id, key):
        raise StorageError("disk offline")

    monkeypatch.setattr(storage, "delete", always_fail)
    now = utcnow()
    first = run_source_cleanups(engine, storage=storage, now=now)
    assert first["retried"] == 1
    assert first["failed"] == 0
    last = first
    for _ in range(2):
        now = now + timedelta(minutes=30)
        last = run_source_cleanups(engine, storage=storage, now=now)
    assert last["failed"] == 1
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        progress = source_cleanup_progress(session)
        assert progress["pending"] == 0
        assert progress["failed"] == 1
        cleanup = session.exec(select(KnowledgeSourceCleanup)).first()
        retry_source_cleanup(session, cleanup.id, now=now)
        session.commit()
        cleanup_id = cleanup.id

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        refreshed = session.get(KnowledgeSourceCleanup, cleanup_id)
        assert refreshed.status == "pending"
        assert refreshed.attempts == 0
        progress = source_cleanup_progress(session)
        assert progress["pending"] == 1
        assert progress["failed"] == 0
        assert progress["oldest_pending_seconds"] >= 0
