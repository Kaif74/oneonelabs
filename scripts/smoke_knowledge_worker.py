"""Opt-in real Linux Celery/Redis/PostgreSQL smoke test on disposable local services.

Start docker-compose.test.yml, migrate, provision oneone_app, and build
oneone-knowledge-review:local first. Set ONEONE_DATABASE_URL to the test runtime
role and ONEONE_REDIS_URL to redis://127.0.0.1:56379/0. No AI providers are used.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import text
from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.db import TenantSession, get_engine
from app.knowledge_jobs import create_job, delete_document_records, recover_jobs
from app.knowledge_queue import publish_job
from app.models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeJob,
    Workspace,
    utcnow,
)
from app.storage import clear_storage_cache, get_storage


def docker(*args):
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, timeout=45
    )


def main():
    os.environ["ONEONE_EMBEDDING_BASE_URL"] = ""
    os.environ["ONEONE_EMBEDDING_MODEL"] = ""
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.redis_url == "redis://127.0.0.1:56379/0", (
        "Use disposable test Redis"
    )
    engine = get_engine()
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
        assert connection.scalar(text("SELECT current_user")) == "oneone_app"
    docker("image", "inspect", "oneone-knowledge-review:local")
    suffix = uuid4().hex
    workspace_id = f"ws_smoke_{suffix}"
    container = f"oneone-knowledge-review-{suffix[:10]}"
    started, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            started.set()
            release.wait(45)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            try:
                self.wfile.write(b"Recovered worker document")
            except OSError:
                pass  # The first worker is deliberately killed during this request.

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def submit(**source):
        with TenantSession(engine, workspace_id=workspace_id) as session:
            document = KnowledgeDocument(
                id=f"doc_{uuid4().hex}",
                name="Worker smoke",
                status="processing",
                revision=1,
            )
            session.add(document)
            session.flush()
            job = create_job(
                session,
                workspace_id=workspace_id,
                document_id=document.id,
                operation="create",
                document_revision=1,
                **source,
            )
            session.commit()
            return job.id, document.id

    def wait_completed(job_id):
        # The worker image imports Celery, the ORM and the embedding stack; a
        # cold CI runner can take well over a minute. Keep a generous budget and
        # surface the worker log if it still does not finish.
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            with TenantSession(engine, workspace_id=workspace_id) as session:
                job = session.get(KnowledgeJob, job_id)
                assert job.status != "failed", job.error
                if job.status == "completed":
                    return job.attempts
            time.sleep(0.25)
        try:
            print(docker("logs", container), file=sys.stderr)
        except Exception:  # noqa: BLE001 - diagnostics only
            pass
        raise AssertionError("Worker did not complete the job within 180 seconds")

    with tempfile.TemporaryDirectory(prefix="oneone-worker-smoke-") as directory:
        os.environ["ONEONE_KNOWLEDGE_STORAGE_DIR"] = directory
        get_settings.cache_clear()
        clear_storage_cache()
        with Session(engine) as session:
            session.add(
                Workspace(id=workspace_id, name="Worker smoke", slug=workspace_id)
            )
            session.commit()
        try:
            key = get_storage().save(
                workspace_id,
                "रिफंड पांच कार्य दिवस\nPrivate upload".encode(),
                suffix=".txt",
            )
            job_id, document_id = submit(
                source_kind="upload", source_path=key, source_name="source.txt"
            )
            assert publish_job(job_id, workspace_id)
            # Accepted work exists before any worker starts.
            with TenantSession(engine, workspace_id=workspace_id) as session:
                assert session.get(KnowledgeJob, job_id).status == "queued"
            docker(
                "run",
                "-d",
                "--pull=never",
                "--name",
                container,
                "--network",
                "oneone-verification_default",
                "--no-healthcheck",
                "-v",
                f"{directory}:/app/knowledge-storage",
                "-e",
                "ONEONE_DATABASE_URL=postgresql+psycopg://oneone_app:local-app-verification-only@db:5432/oneone_test",
                "-e",
                "ONEONE_REDIS_URL=redis://redis:6379/0",
                "-e",
                "ONEONE_KNOWLEDGE_STORAGE_DIR=/app/knowledge-storage",
                "-e",
                "ONEONE_ALLOW_PRIVATE_WEBHOOKS=true",
                "--entrypoint",
                "celery",
                "oneone-knowledge-review:local",
                "-A",
                "app.celery_app:celery_app",
                "worker",
                "--queues=knowledge",
                "--concurrency=2",
                "--loglevel=WARNING",
            )
            assert wait_completed(job_id) == 1
            assert not get_storage().exists(workspace_id, key)
            assert publish_job(job_id, workspace_id) and publish_job(
                job_id, workspace_id
            )
            with TenantSession(engine, workspace_id=workspace_id) as session:
                document = session.get(KnowledgeDocument, document_id)
                assert "रिफंड" in document.content
                assert (
                    len(
                        session.exec(
                            select(KnowledgeChunk).where(
                                KnowledgeChunk.document_id == document_id
                            )
                        ).all()
                    )
                    == document.chunks_count
                )

            killed_job, _ = submit(
                source_kind="url",
                source_url=f"http://host.docker.internal:{server.server_port}/source",
            )
            assert publish_job(killed_job, workspace_id)
            assert started.wait(60), "Worker did not start the controlled URL fetch"
            docker("kill", container)
            with TenantSession(engine, workspace_id=workspace_id) as session:
                job = session.get(KnowledgeJob, killed_job)
                assert job.status == "running"
                job.lease_expires_at = utcnow() - timedelta(seconds=1)
                session.add(job)
                session.commit()
            counts = recover_jobs(engine)
            assert counts["requeued"] >= 1 and counts["published"] >= 1
            release.set()
            docker("start", container)
            assert wait_completed(killed_job) == 2
            with TenantSession(engine, workspace_id=workspace_id) as session:
                assert session.get(KnowledgeJob, job_id).attempts == 1
            print(
                "Real worker: queued upload, private source, Unicode indexing, "
                "duplicate delivery, process kill and lease recovery passed"
            )
        finally:
            release.set()
            subprocess.run(
                ["docker", "rm", "-f", container], check=False, capture_output=True, timeout=30
            )
            with TenantSession(engine, workspace_id=workspace_id) as session:
                for document in session.exec(
                    select(KnowledgeDocument).with_for_update()
                ).all():
                    delete_document_records(session, document)
                # A successful run leaves an immutable index version referencing
                # the workspace; remove the smoke workspace's indexing rows too.
                from app.models import (
                    KnowledgeIndex,
                    KnowledgeIndexChunk,
                    KnowledgeIndexDocument,
                    KnowledgeIndexJob,
                    KnowledgeIndexVersion,
                )

                for model in (
                    KnowledgeIndexChunk,
                    KnowledgeIndexDocument,
                    KnowledgeIndexJob,
                    KnowledgeIndexVersion,
                ):
                    for row in session.exec(
                        select(model).where(model.workspace_id == workspace_id)
                    ).all():
                        session.delete(row)
                index_row = session.get(KnowledgeIndex, workspace_id)
                if index_row is not None:
                    session.delete(index_row)
                session.commit()
            with Session(engine) as session:
                session.delete(session.get(Workspace, workspace_id))
                session.commit()
            server.shutdown()
            server.server_close()
            engine.dispose()


if __name__ == "__main__":
    main()
