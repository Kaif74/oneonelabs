from fastapi.testclient import TestClient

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


def test_list_seeded_documents(client: TestClient) -> None:
    response = client.get("/api/v1/knowledge/documents")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 5
    assert body["items"][0]["agent_names"]
    assert {item["id"] for item in body["items"]} >= {"doc_cancellation", "doc_spa"}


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


def test_create_update_reindex_and_delete_document(client: TestClient) -> None:
    created = client.post(
        "/api/v1/knowledge/documents",
        json={
            "name": "Zephyr Playbook.md",
            "type": "Markdown",
            "content": LONG_CONTENT,
            "agent_ids": ["support-triage-agent"],
        },
    )
    assert created.status_code == 201
    document = created.json()
    document_id = document["id"]
    assert document["status"] == "indexed"
    assert document["chunks_count"] >= 2
    assert document["tokens_count"] > 0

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
    assert updated.status_code == 200
    assert updated.json()["chunks_count"] == 1
    assert updated.json()["tokens_count"] < document["tokens_count"]

    reindexed = client.post(f"/api/v1/knowledge/documents/{document_id}/reindex")
    assert reindexed.status_code == 200
    assert reindexed.json()["chunks_count"] == 1

    deleted = client.delete(f"/api/v1/knowledge/documents/{document_id}")
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/knowledge/documents/{document_id}").status_code == 404
    assert client.get(f"/api/v1/knowledge/documents/{document_id}/chunks").status_code == 404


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

def test_upload_markdown_document(client: TestClient) -> None:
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
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "Refund playbook"
    assert body["type"] == "Markdown"
    assert body["status"] == "indexed"
    assert "five business days" in body["content"]
    assert body["agent_names"] == ["Support Triage Agent"]


def test_upload_rejects_unsupported_file_type(client: TestClient) -> None:
    response = client.post(
        "/api/v1/knowledge/documents/upload",
        files={"file": ("image.png", b"\x89PNG\r\n", "image/png")},
    )
    assert response.status_code == 422
    assert "Unsupported file type" in response.json()["detail"]


def test_url_source_is_fetched_and_indexed(
    client: TestClient, monkeypatch
) -> None:
    from app.api.routes import knowledge as knowledge_routes

    monkeypatch.setattr(
        knowledge_routes,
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
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["content"] == "Fetched page about the zephyr onboarding flow."
    assert body["status"] == "indexed"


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
