from fastapi.testclient import TestClient
from sqlmodel import select

from app.core.db import TenantSession
from app.ingestion import IngestionError
from app.knowledge_jobs import process_job
from app.models import KnowledgeDocument, KnowledgeJob
from app.storage import StorageError, get_storage

DEMO_WORKSPACE_ID = "ws_demo"
ACME_WORKSPACE_ID = "ws_acme"

LONG_CONTENT = (
    "Zephyr onboarding guide\n\n"
    "The zephyr onboarding flow starts with a workspace audit. Invite the administrators, "
    "confirm the data residency region, and connect the first knowledge source. The audit "
    "normally takes one business day. Keep the checklist open until every owner signs off.\n\n"
    "Zephyr voice configuration\n\n"
    "Select a voice from the open-source library, set the speaking rate, and preview the "
    "first message. The default pipeline uses Kokoro for synthesis and Silero for voice "
    "activity detection. Change providers only after a regression test run.\n\n"
    "Zephyr launch checklist\n\n"
    "Run the full test suite, review guardrails, and route a staging phone number. Verify "
    "the handoff policy and the recording disclosure before enabling production traffic.\n\n"
    "Zephyr billing and limits\n\n"
    "Workspace billing is metered per conversation minute with a monthly ceiling. Alert "
    "the finance owner at 80 percent of the ceiling and pause outbound campaigns rather "
    "than inbound calls when the ceiling is reached. Export the usage ledger on the first "
    "business day of every month for reconciliation."
)


def pending_job_ids(engine, workspace_id: str = DEMO_WORKSPACE_ID) -> list[str]:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        return [
            job.id
            for job in session.exec(
                select(KnowledgeJob).where(KnowledgeJob.status == "queued")
            ).all()
        ]


def run_jobs(
    engine,
    *,
    job_ids: list[str] | None = None,
    workspace_id: str = DEMO_WORKSPACE_ID,
    **kwargs,
) -> list[dict]:
    ids = job_ids if job_ids is not None else pending_job_ids(engine, workspace_id)
    return [
        process_job(
            job_id,
            workspace_id,
            engine=engine,
            publish=lambda *_: True,
            **kwargs,
        )
        for job_id in ids
    ]


def read_document(engine, document_id: str, workspace_id: str = DEMO_WORKSPACE_ID):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        return session.get(KnowledgeDocument, document_id)


def read_job(engine, job_id: str, workspace_id: str = DEMO_WORKSPACE_ID):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        return session.get(KnowledgeJob, job_id)


def test_list_seeded_documents(client: TestClient) -> None:
    response = client.get("/api/v1/knowledge/documents")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert body["items"][0]["agent_names"]
    assert {item["id"] for item in body["items"]} >= {"doc_cancellation", "doc_spa"}
    assert body["items"][0]["latest_job"] is None


def test_document_detail_and_chunks(client: TestClient) -> None:
    detail = client.get("/api/v1/knowledge/documents/doc_cancellation")
    assert detail.status_code == 200
    body = detail.json()
    assert "48 hours" in body["content"]
    assert body["chunks_count"] >= 1

    chunks = client.get("/api/v1/knowledge/documents/doc_cancellation/chunks")
    assert chunks.status_code == 200
    assert chunks.json()["total"] == body["chunks_count"]
    assert chunks.json()["items"][0]["ordinal"] == 0


def test_search_returns_citations(client: TestClient) -> None:
    response = client.post(
        "/api/v1/knowledge/search",
        json={"query": "cancellation fee inside 48 hours", "top_k": 3},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["results"]
    assert body["results"][0]["document_id"] == "doc_cancellation"
    assert body["results"][0]["score"] > 0
    assert body["results"][0]["document_name"] == "Cancellation Policy.md"


def test_search_filters_by_agent(client: TestClient) -> None:
    hotel = client.post(
        "/api/v1/knowledge/search",
        json={"query": "parking", "agent_id": "hotel-reservation-agent"},
    )
    assert hotel.status_code == 200
    assert {hit["document_id"] for hit in hotel.json()["results"]} >= {"doc_hotel_policies"}

    support = client.post(
        "/api/v1/knowledge/search",
        json={"query": "parking", "agent_id": "support-triage-agent"},
    )
    assert support.status_code == 200
    assert support.json()["results"] == []

    missing = client.post(
        "/api/v1/knowledge/search",
        json={"query": "parking", "agent_id": "missing-agent"},
    )
    assert missing.status_code == 404


def test_create_update_reindex_and_delete_document(
    client: TestClient, engine
) -> None:
    created = client.post(
        "/api/v1/knowledge/documents",
        json={
            "name": "Zephyr Playbook.md",
            "type": "Markdown",
            "content": LONG_CONTENT,
            "agent_ids": ["support-triage-agent"],
        },
    )
    assert created.status_code == 202, created.text
    submission = created.json()
    document = submission["document"]
    document_id = document["id"]
    assert document["status"] == "processing"
    assert submission["job"]["status"] == "queued"

    # The accepted job is durable even before a worker runs.
    queued = client.get(f"/api/v1/knowledge/jobs?document_id={document_id}")
    assert queued.status_code == 200
    assert queued.json()["total"] == 1

    results = run_jobs(engine)
    assert results == [{"status": "completed"}]

    detail = client.get(f"/api/v1/knowledge/documents/{document_id}").json()
    assert detail["status"] == "indexed"
    assert detail["chunks_count"] >= 2
    assert detail["tokens_count"] > 0
    assert detail["latest_job"]["status"] == "completed"

    found = client.post(
        "/api/v1/knowledge/search",
        json={"query": "zephyr", "agent_id": "support-triage-agent"},
    ).json()
    assert found["results"]
    assert found["results"][0]["document_id"] == document_id

    updated = client.patch(
        f"/api/v1/knowledge/documents/{document_id}",
        json={"content": "Short replacement content about zephyr."},
    )
    assert updated.status_code == 202, updated.text
    updated_body = updated.json()
    assert updated_body["document"]["status"] == "indexed"
    assert updated_body["document"]["content"] == LONG_CONTENT
    assert updated_body["job"]["status"] == "queued"

    # The prior index stays searchable while the rebuild is queued.
    still_found = client.post(
        "/api/v1/knowledge/search",
        json={"query": "workspace audit", "agent_id": "support-triage-agent"},
    ).json()
    assert still_found["results"]

    run_jobs(engine)
    detail = client.get(f"/api/v1/knowledge/documents/{document_id}").json()
    assert detail["content"] == "Short replacement content about zephyr."
    assert detail["chunks_count"] == 1
    assert detail["tokens_count"] < 20

    reindexed = client.post(f"/api/v1/knowledge/documents/{document_id}/reindex")
    assert reindexed.status_code == 202, reindexed.text
    assert reindexed.json()["job"]["operation"] == "reindex"
    run_jobs(engine)
    assert client.get(f"/api/v1/knowledge/documents/{document_id}").json()["chunks_count"] == 1

    deleted = client.delete(f"/api/v1/knowledge/documents/{document_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/knowledge/documents/{document_id}").status_code == 404
    assert client.get(f"/api/v1/knowledge/documents/{document_id}/chunks").status_code == 404
    assert read_document(engine, document_id) is None


def test_metadata_only_patch_returns_document_detail(client: TestClient) -> None:
    response = client.patch(
        "/api/v1/knowledge/documents/doc_cancellation",
        json={"name": "Cancellation Policy (2026).md"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["job"] is None
    assert body["document"]["name"] == "Cancellation Policy (2026).md"
    assert body["document"]["status"] == "indexed"


def test_create_document_validates_agent(client: TestClient) -> None:
    response = client.post(
        "/api/v1/knowledge/documents",
        json={"name": "Orphan", "content": "Nothing", "agent_ids": ["missing-agent"]},
    )
    assert response.status_code == 422
    assert "Unknown agent ids" in response.json()["detail"]


def test_stats(client: TestClient) -> None:
    response = client.get("/api/v1/knowledge/stats")
    assert response.status_code == 200
    body = response.json()
    assert body["documents"] == 5
    assert body["indexed"] == 4
    assert body["processing"] == 1
    assert body["chunks"] > 0


def test_upload_markdown_document(client: TestClient, engine) -> None:
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={
            "file": (
                "refund-playbook.md",
                b"# Refund playbook\n\nRefunds are issued within five business days.",
                "text/markdown",
            )
        },
        data={"name": "Refund playbook", "agent_ids": "support-triage-agent"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    document_id = body["document"]["id"]
    assert body["document"]["name"] == "Refund playbook"
    assert body["document"]["type"] == "Markdown"
    assert body["document"]["status"] == "processing"
    assert body["document"]["agent_names"] == ["Support Triage Agent"]

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(KnowledgeJob, body["job"]["id"])
        assert job is not None
        assert job.source_path
        source_path = job.source_path
    assert get_storage().exists(DEMO_WORKSPACE_ID, source_path)

    run_jobs(engine)
    detail = client.get(f"/api/v1/knowledge/documents/{document_id}").json()
    assert detail["status"] == "indexed"
    assert "five business days" in detail["content"]
    assert not get_storage().exists(DEMO_WORKSPACE_ID, source_path)


def test_upload_rejects_unsupported_file_type(client: TestClient) -> None:
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("image.png", b"\x89PNG\r\n", "image/png")},
    )
    assert response.status_code == 422
    assert "Unsupported file type" in response.json()["detail"]


def test_url_source_is_fetched_and_indexed(
    client: TestClient, engine, monkeypatch
) -> None:
    from app import knowledge_jobs

    monkeypatch.setattr(
        knowledge_jobs,
        "fetch_url_text",
        lambda url: "Fetched page about the zephyr onboarding flow.",
    )
    created = client.post(
        "/api/v1/knowledge/documents",
        json={
            "name": "Zephyr page",
            "type": "URL",
            "content": "https://example.com/zephyr",
            "agent_ids": ["support-triage-agent"],
        },
    )
    assert created.status_code == 202, created.text
    body = created.json()
    assert body["document"]["content"] == ""
    assert body["job"]["status"] == "queued"

    run_jobs(engine)
    detail = client.get(
        f"/api/v1/knowledge/documents/{body['document']['id']}"
    ).json()
    assert detail["content"] == "Fetched page about the zephyr onboarding flow."
    assert detail["status"] == "indexed"


def test_url_source_rejects_private_hosts(client: TestClient) -> None:
    response = client.post(
        "/api/v1/knowledge/documents",
        json={
            "name": "Internal page",
            "type": "URL",
            "content": "http://localhost:8000/secret",
        },
    )
    assert response.status_code == 422
    assert "Private and loopback" in response.json()["detail"]


def test_job_list_detail_and_retry(client: TestClient, engine) -> None:
    created = client.post(
        "/api/v1/knowledge/documents",
        json={"name": "Retry me", "content": "Original indexable text."},
    )
    assert created.status_code == 202
    job_id = created.json()["job"]["id"]
    document_id = created.json()["document"]["id"]

    listed = client.get(f"/api/v1/knowledge/jobs?document_id={document_id}")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["status"] == "queued"

    detail = client.get(f"/api/v1/knowledge/jobs/{job_id}")
    assert detail.status_code == 200
    assert detail.json()["retryable"] is False

    not_failed = client.post(f"/api/v1/knowledge/jobs/{job_id}/retry")
    assert not_failed.status_code == 409

    run_jobs(
        engine,
        index_builder=lambda _text: (_ for _ in ()).throw(
            IngestionError("The source is malformed")
        ),
    )
    failed = client.get(f"/api/v1/knowledge/jobs/{job_id}").json()
    assert failed["status"] == "failed"
    assert failed["retryable"] is True
    assert failed["error"]

    retried = client.post(f"/api/v1/knowledge/jobs/{job_id}/retry")
    assert retried.status_code == 202, retried.text
    new_job_id = retried.json()["job"]["id"]
    assert new_job_id != job_id
    run_jobs(engine)
    assert client.get(f"/api/v1/knowledge/jobs/{new_job_id}").json()["status"] == "completed"


def test_jobs_are_scoped_to_the_workspace(client: TestClient, engine) -> None:
    created = client.post(
        "/api/v1/knowledge/documents",
        json={"name": "Scoped", "content": "Scoped workspace text."},
    )
    assert created.status_code == 202
    document_id = created.json()["document"]["id"]
    job_id = created.json()["job"]["id"]

    switched = client.post(
        "/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID}
    )
    assert switched.status_code == 200, switched.text

    assert client.get(f"/api/v1/knowledge/documents/{document_id}").status_code == 404
    assert client.get(f"/api/v1/knowledge/jobs/{job_id}").status_code == 404
    assert client.post(f"/api/v1/knowledge/jobs/{job_id}/retry").status_code == 404
    assert client.get(f"/api/v1/knowledge/jobs?document_id={document_id}").json()["total"] == 0

    rejected = process_job(job_id, ACME_WORKSPACE_ID, engine=engine)
    assert rejected["status"] == "rejected"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(KnowledgeJob, job_id)
        assert job is not None
        assert job.status == "queued"
    try:
        get_storage().read(ACME_WORKSPACE_ID, f"{DEMO_WORKSPACE_ID}/missing.txt")
    except StorageError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("Cross-workspace storage read was allowed")


def test_hindi_source_is_searchable(client: TestClient, engine) -> None:
    content = (
        "ग्राहक सहायता नीति\n\n"
        "रिफंड पांच कार्य दिवसों के भीतर मूल भुगतान विधि पर जारी किया जाता है। "
        "रद्दीकरण शुल्क चालीस घंटे से पहले लागू नहीं होता।"
    )
    created = client.post(
        "/api/v1/knowledge/documents",
        json={"name": "सहायता नीति", "type": "Text", "content": content},
    )
    assert created.status_code == 202
    run_jobs(engine)
    found = client.post(
        "/api/v1/knowledge/search", json={"query": "रिफंड कार्य दिवस"}
    )
    assert found.status_code == 200
    assert found.json()["results"]
    assert found.json()["results"][0]["document_id"] == created.json()["document"]["id"]
