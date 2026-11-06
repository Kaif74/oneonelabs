from fastapi.testclient import TestClient

from app.schemas import RuntimeReply, TranscriptItem


def test_public_web_channel_exposes_only_live_web_channels(client: TestClient) -> None:
    web = client.get("/api/v1/public/channels/web")
    assert web.status_code == 200
    body = web.json()
    assert body["id"] == "web"
    assert body["status"] == "live"
    assert body["agent_id"] == "support-triage-agent"
    assert body["agent_name"] == "Support Triage Agent"
    assert body["greeting"]

    # Non-web channels have no public transport yet.
    assert client.get("/api/v1/public/channels/whatsapp").status_code == 404
    assert client.get("/api/v1/public/channels/missing").status_code == 404


def test_public_session_requires_allowed_origin(client: TestClient) -> None:
    blocked = client.post(
        "/api/v1/public/channels/web/sessions",
        headers={"Origin": "https://evil.example"},
        json={"user_name": "Visitor"},
    )
    assert blocked.status_code == 403
    assert "origin" in blocked.json()["detail"].lower()

    created = client.post(
        "/api/v1/public/channels/web/sessions",
        headers={"Origin": "https://oneone.dev"},
        json={"user_name": "Visitor"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["session_id"].startswith("rt_")
    assert body["status"] == "active"
    assert body["greeting"]
    assert isinstance(body["transcript"], list)


def test_public_message_and_session_isolation(
    client: TestClient, monkeypatch
) -> None:
    headers = {"Origin": "https://oneone.dev"}
    created = client.post(
        "/api/v1/public/channels/web/sessions",
        headers=headers,
        json={"user_name": "Visitor"},
    )
    assert created.status_code == 201
    session_id = created.json()["session_id"]

    second = client.post(
        "/api/v1/channels",
        json={
            "id": "web_second",
            "kind": "web",
            "name": "Second widget",
            "status": "live",
            "agent_id": "support-triage-agent",
            "allowed_domains": ["oneone.dev"],
        },
    )
    assert second.status_code == 201, second.text

    def fake_process(session, runtime, agent, text):
        return RuntimeReply(
            session_id=runtime.id,
            message=TranscriptItem(
                id="tr_test",
                role="agent",
                text="Hello from the agent",
                time="0:01",
            ),
            citations=[],
            tool_calls=[],
            guardrails=[],
            provider="openai-compatible",
            provider_error=None,
            took_ms=12.5,
            session_status=runtime.status,
        )

    monkeypatch.setattr("app.api.routes.public.process_message", fake_process)

    wrong_channel = client.post(
        f"/api/v1/public/channels/web_second/sessions/{session_id}/messages",
        headers=headers,
        json={"text": "hello"},
    )
    assert wrong_channel.status_code == 404

    reply = client.post(
        f"/api/v1/public/channels/web/sessions/{session_id}/messages",
        headers=headers,
        json={"text": "hello"},
    )
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["message"]["text"] == "Hello from the agent"
    assert body["session_id"] == session_id

    ended = client.post(
        f"/api/v1/public/channels/web/sessions/{session_id}/end",
        headers=headers,
    )
    assert ended.status_code == 200
    assert ended.json()["status"] == "ended"

    after = client.post(
        f"/api/v1/public/channels/web/sessions/{session_id}/messages",
        headers=headers,
        json={"text": "again"},
    )
    assert after.status_code == 409


def test_embed_page_and_widget_script_are_served(client: TestClient) -> None:
    page = client.get("/embed/channels/web")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "frame-ancestors" in page.headers["content-security-policy"]
    assert "x-frame-options" not in page.headers
    assert "api/v1/public/channels" in page.text

    assert client.get("/embed/channels/whatsapp").status_code == 404
    assert client.get("/embed/channels/missing").status_code == 404

    widget = client.get("/widget.js")
    assert widget.status_code == 200
    assert "javascript" in widget.headers["content-type"]
    assert "__oneoneWidgetLoaded" in widget.text
    assert "/embed/channels/" in widget.text


def test_public_sessions_refuse_non_live_channels(client: TestClient) -> None:
    client.patch("/api/v1/channels/web", json={"status": "paused"})
    blocked = client.post(
        "/api/v1/public/channels/web/sessions",
        headers={"Origin": "https://oneone.dev"},
        json={},
    )
    assert blocked.status_code == 409
    assert "not live" in blocked.json()["detail"].lower()
