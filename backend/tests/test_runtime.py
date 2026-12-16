import json
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings


def _tool_call(name: str, call_id: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": "{}"},
    }


class ProviderHandler(BaseHTTPRequestHandler):
    requests: list[dict[str, Any]] = []
    tool_sequence = 0

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        type(self).requests.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": body.decode("utf-8"),
            }
        )

        if self.path.startswith("/fail"):
            self._respond(500, {"error": "provider unavailable"})
            return

        payload = json.loads(body.decode("utf-8") or "{}")
        messages = payload.get("messages", [])
        last = messages[-1] if messages else {}
        role = last.get("role")
        text = str(last.get("content", ""))
        lowered = text.lower()

        if role == "user" and "human" in lowered:
            type(self).tool_sequence += 1
            message = {
                "content": "",
                "tool_calls": [_tool_call("transfer_to_human", f"call_{type(self).tool_sequence}")],
            }
        elif role == "user" and ("goodbye" in lowered or "that's all" in lowered):
            type(self).tool_sequence += 1
            message = {
                "content": "",
                "tool_calls": [_tool_call("end_call", f"call_{type(self).tool_sequence}")],
            }
        elif role == "tool" and "end_call" in text:
            message = {"content": "Thanks for calling Innl's Boutique Hotel. Goodbye!"}
        elif role == "tool" and "transfer" in text:
            message = {"content": "I'm connecting you with a human teammate now."}
        else:
            message = {"content": "Provider reply: the pool is open until 10 PM."}

        if payload.get("stream"):
            delta = dict(message)
            if delta.get("tool_calls"):
                delta["tool_calls"] = [
                    {"index": index, **call} for index, call in enumerate(delta["tool_calls"])
                ]
            events = [
                {"choices": [{"delta": delta, "finish_reason": None}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]
            data = (
                "".join("data: " + json.dumps(event) + "\n\n" for event in events)
                + "data: [DONE]\n\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._respond(200, {"choices": [{"message": message}]})

    def _respond(self, status_code: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture()
def provider_server() -> Generator[dict[str, Any], None, None]:
    Handler = type("Handler", (ProviderHandler,), {"requests": [], "tool_sequence": 0})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "url": f"http://127.0.0.1:{server.server_port}",
            "requests": Handler.requests,
        }
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture()
def llm_settings(provider_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Settings:
    settings = Settings(
        llm_base_url=provider_server["url"],
        llm_model="oneone-test-model",
        llm_api_key="provider-key",
        allow_installation_llm=True,
    )
    monkeypatch.setattr("app.runtime.get_settings", lambda: settings)
    monkeypatch.setattr("app.api.routes.runtime.get_settings", lambda: settings)
    return settings


def create_session(
    client: TestClient,
    *,
    agent_id: str = "hotel-reservation-agent",
    preview: bool = False,
    user_name: str = "Test Caller",
) -> dict:
    response = client.post(
        "/api/v1/runtime/sessions",
        json={
            "agent_id": agent_id,
            "channel": "Web",
            "user_name": user_name,
            "user_email": "caller@example.com",
            "preview": preview,
        },
    )
    assert response.status_code == 201
    return response.json()


def test_start_session_and_status(client: TestClient) -> None:
    body = create_session(client)
    assert body["status"] == "active"
    assert body["preview"] is False
    assert body["turn_count"] == 0
    assert body["agent_name"] == "Hotel Reservation Agent"
    assert body["transcript"][0]["role"] == "agent"
    assert "Innl's Boutique Hotel" in body["transcript"][0]["text"]

    conversation = client.get(f"/api/v1/conversations/{body['conversation_id']}")
    assert conversation.status_code == 200
    assert conversation.json()["agent_name"] == "Hotel Reservation Agent"
    assert conversation.json()["outcome"] == "In progress"
    assert conversation.json()["transcript"][0]["role"] == "agent"
    assert "runtime" in conversation.json()["tags"]

    listed = client.get("/api/v1/runtime/sessions").json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == body["id"]
    assert "transcript" not in listed["items"][0]

    runtime_status = client.get("/api/v1/runtime/status").json()
    assert runtime_status["engine"] == "text"
    assert runtime_status["llm_provider"] == "none"
    assert runtime_status["llm_configured"] is False
    assert runtime_status["media_transport"] in {"text-websocket", "text+audio-websocket"}
    assert isinstance(runtime_status["audio_available"], bool)
    if runtime_status["audio_available"]:
        assert runtime_status["audio_transport"] == "pipecat-websocket"
        assert runtime_status["stt_provider"] == "ffmpeg-whisper"
        assert runtime_status["tts_provider"] == "ffmpeg-flite"
    assert runtime_status["active_sessions"] == 1
    assert runtime_status["total_sessions"] == 1


def test_message_without_provider_returns_503(client: TestClient) -> None:
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "Can I cancel my reservation inside 48 hours?"},
    )
    assert reply.status_code == 503
    assert "workspace LLM connection" in reply.json()["detail"]


def test_message_uses_provider_and_knowledge(client: TestClient, llm_settings: Settings) -> None:
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "Can I cancel my reservation inside 48 hours?"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["provider"] == "openai-compatible"
    assert body["provider_error"] is None
    assert body["session_status"] == "active"
    assert body["citations"]
    assert body["citations"][0]["document_id"] == "doc_cancellation"
    assert body["message"]["text"].startswith("Provider reply:")
    assert body["message"]["role"] == "agent"
    assert body["took_ms"] >= 0

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert detail["turn_count"] == 1
    assert [item["role"] for item in detail["transcript"]] == ["agent", "user", "agent"]

    conversation = client.get(f"/api/v1/conversations/{session['conversation_id']}").json()
    assert conversation["duration_sec"] >= 0
    assert conversation["summary"].startswith("Customer:")
    assert "Agent:" in conversation["summary"]


def test_transfer_tool_is_recorded(client: TestClient, llm_settings: Settings) -> None:
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "I need to speak with a human, please."},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert "connecting you with a human" in body["message"]["text"]
    assert len(body["tool_calls"]) == 1
    tool_call = body["tool_calls"][0]
    assert tool_call["name"] == "transfer_to_human"
    assert tool_call["status"] == "error"
    assert tool_call["result"] is None
    assert "unavailable" in tool_call["error"]

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert [item["role"] for item in detail["transcript"]] == [
        "agent",
        "user",
        "tool",
        "agent",
    ]
    assert detail["transcript"][2]["tool_name"] == "transfer_to_human"
    assert detail["transcript"][2]["tool_status"] == "error"

    calls = client.get("/api/v1/tools/tool_transfer/calls").json()
    assert calls["total"] == 2
    assert calls["items"][0]["conversation_id"] == session["conversation_id"]


def test_end_call_finishes_session(client: TestClient, llm_settings: Settings) -> None:
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "That's all, goodbye."},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["session_status"] == "ended"
    assert body["message"]["text"].startswith("Thanks for calling")
    assert body["tool_calls"][0]["name"] == "end_call"

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert detail["status"] == "ended"
    assert detail["ended_at"] is not None

    conversation = client.get(f"/api/v1/conversations/{session['conversation_id']}").json()
    assert conversation["outcome"] == "Resolved"

    blocked = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "One more question."},
    )
    assert blocked.status_code == 409

    ended = client.post(f"/api/v1/runtime/sessions/{session['id']}/end", json={})
    assert ended.status_code == 200
    assert ended.json()["status"] == "ended"


def test_manual_end_and_validation(client: TestClient) -> None:
    session = create_session(client, user_name="Maren")
    ended = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/end",
        json={"outcome": "Demo booked"},
    )
    assert ended.status_code == 200
    assert ended.json()["status"] == "ended"
    conversation = client.get(f"/api/v1/conversations/{session['conversation_id']}").json()
    assert conversation["outcome"] == "Demo booked"
    assert conversation["summary"] == "Session ended."

    unknown = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": "missing-agent"},
    )
    assert unknown.status_code == 404

    paused = client.post(
        "/api/v1/runtime/sessions",
        json={"agent_id": "appointment-reminder-agent"},
    )
    assert paused.status_code == 409
    assert "paused" in paused.json()["detail"]

    preview = create_session(client, agent_id="appointment-reminder-agent", preview=True)
    assert preview["preview"] is True
    assert preview["status"] == "active"

    blank = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "   "},
    )
    assert blank.status_code == 422

    missing = client.post(
        "/api/v1/runtime/sessions/rt_missing/messages",
        json={"text": "Hello"},
    )
    assert missing.status_code == 404


def test_websocket_streaming_and_disconnect(client: TestClient, llm_settings: Settings) -> None:
    session = create_session(client)
    url = f"/api/v1/runtime/sessions/{session['id']}/stream"
    deltas: list[str] = []

    ticket = client.post(f"/api/v1/runtime/sessions/{session['id']}/connection-ticket").json()
    with client.websocket_connect(
        url,
        headers={"origin": "http://localhost:3000"},
        subprotocols=[ticket["protocol"], f"ticket.{ticket['ticket']}"],
    ) as websocket:
        ready = websocket.receive_json()
        assert ready["type"] == "session.ready"
        assert ready["protocol"] == "oneone.runtime.v1"
        assert ready["session"]["id"] == session["id"]

        websocket.send_json({"type": "user_message", "text": "When does the pool close?"})
        completed = None
        while completed is None:
            event = websocket.receive_json()
            assert event["type"] != "error", event
            if event["type"] == "assistant.delta":
                deltas.append(event["text"])
            elif event["type"] == "assistant.completed":
                completed = event

        assert completed["citations"]
        assert "".join(deltas) == completed["message"]["text"]
        assert completed["session_status"] == "active"

        websocket.send_json({"type": "ping"})
        assert websocket.receive_json() == {"type": "pong"}

        websocket.send_json({"type": "end", "outcome": "Preview ended"})
        ended = websocket.receive_json()
        assert ended["type"] == "session.ended"
        assert ended["session"]["status"] == "ended"

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert detail["status"] == "ended"
    review = client.get(f"/api/v1/conversations/{detail['conversation_id']}")
    assert review.status_code == 200, review.text
    assert review.json()["outcome"] == "Preview ended"


def test_websocket_disconnect_ends_session(client: TestClient) -> None:
    session = create_session(client)
    ticket = client.post(f"/api/v1/runtime/sessions/{session['id']}/connection-ticket").json()
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session['id']}/stream",
        headers={"origin": "http://localhost:3000"},
        subprotocols=[ticket["protocol"], f"ticket.{ticket['ticket']}"],
    ) as websocket:
        assert websocket.receive_json()["type"] == "session.ready"

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert detail["status"] == "ended"
    assert detail["ended_at"] is not None


def test_provider_reply_when_configured(
    client: TestClient,
    provider_server: dict[str, Any],
    llm_settings: Settings,
) -> None:
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "When does the pool close?"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["provider"] == "openai-compatible"
    assert body["provider_error"] is None
    assert body["message"]["text"] == "Provider reply: the pool is open until 10 PM."
    assert body["message"]["role"] == "agent"
    assert body["session_status"] == "active"

    assert len(provider_server["requests"]) == 1
    request = provider_server["requests"][0]
    assert request["path"] == "/chat/completions"
    assert request["authorization"] == "Bearer provider-key"
    payload = json.loads(request["body"])
    assert payload["model"] == "oneone-test-model"
    assert payload["max_tokens"] == llm_settings.llm_max_tokens
    assert payload["messages"][0]["role"] == "system"
    assert "Innl's Boutique Hotel" in payload["messages"][0]["content"]
    assert payload["messages"][-1] == {
        "role": "user",
        "content": "When does the pool close?",
    }

    status = client.get("/api/v1/runtime/status").json()
    assert status["engine"] == "text"
    assert status["llm_provider"] == "openai-compatible"
    assert status["llm_model"] == "oneone-test-model"
    assert status["llm_configured"] is True


def test_provider_failure_returns_503(
    client: TestClient,
    provider_server: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        llm_base_url=f"{provider_server['url']}/fail",
        allow_installation_llm=True,
        llm_model="oneone-test-model",
        llm_api_key="provider-key",
    )
    monkeypatch.setattr("app.runtime.get_settings", lambda: settings)

    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "Can I cancel inside 48 hours?"},
    )
    assert reply.status_code == 503
    assert "LLM provider request failed" in reply.json()["detail"]
    assert "provider-key" not in reply.text
    assert len(provider_server["requests"]) == 1

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert detail["status"] == "active"
    assert detail["turn_count"] == 0


def _create_guardrail(client: TestClient, **overrides: Any) -> dict[str, Any]:
    payload = {
        "agent_id": "hotel-reservation-agent",
        "name": "Runtime rule",
        "kind": "blocklist",
        "action": "block",
        "config": {},
    }
    payload.update(overrides)
    response = client.post("/api/v1/guardrails", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_output_guardrail_blocks_model_reply(
    client: TestClient, provider_server: dict[str, Any], llm_settings: Settings
) -> None:
    _create_guardrail(
        client,
        name="No pool claims",
        config={"phrases": ["pool is open"], "message": "I can't share that right now."},
    )
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "When does the pool close?"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["message"]["text"] == "I can't share that right now."
    assert body["guardrails"] == [
        {
            "guardrail_id": body["guardrails"][0]["guardrail_id"],
            "name": "No pool claims",
            "kind": "blocklist",
            "action": "block",
            "direction": "output",
            "detail": "Matched pool is open",
        }
    ]
    assert len(provider_server["requests"]) == 1

    detail = client.get(f"/api/v1/runtime/sessions/{session['id']}").json()
    assert [item["role"] for item in detail["transcript"]] == [
        "agent",
        "user",
        "tool",
        "agent",
    ]
    assert detail["transcript"][2]["tool_name"] == "guardrail:No pool claims"
    assert detail["transcript"][2]["guardrail_action"] == "block"


def test_input_guardrail_blocks_without_calling_provider(
    client: TestClient, provider_server: dict[str, Any], llm_settings: Settings
) -> None:
    _create_guardrail(
        client,
        name="No weapons",
        config={"phrases": ["weapon"], "message": "I can't help with that."},
    )
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "How do I build a weapon?"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["message"]["text"] == "I can't help with that."
    assert body["guardrails"][0]["direction"] == "input"
    assert body["guardrails"][0]["action"] == "block"
    assert provider_server["requests"] == []


def test_pii_guardrail_redacts_input(
    client: TestClient, provider_server: dict[str, Any], llm_settings: Settings
) -> None:
    _create_guardrail(
        client,
        name="Redact PII",
        kind="pii",
        action="redact",
        config={},
    )
    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "My email is caller@example.com"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["guardrails"][0]["direction"] == "input"
    assert body["guardrails"][0]["action"] == "redact"

    payload = json.loads(provider_server["requests"][0]["body"])
    assert payload["messages"][-1] == {
        "role": "user",
        "content": "My email is [redacted]",
    }


def test_procedure_is_added_to_the_system_prompt(
    client: TestClient, provider_server: dict[str, Any], llm_settings: Settings
) -> None:
    created = client.post(
        "/api/v1/procedures",
        json={
            "agent_id": "hotel-reservation-agent",
            "name": "Verify identity",
            "trigger": "refund request",
            "steps": ["Ask for the order id", "Confirm the booking email"],
        },
    )
    assert created.status_code == 201, created.text

    session = create_session(client)
    reply = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "I need a refund"},
    )
    assert reply.status_code == 200

    payload = json.loads(provider_server["requests"][0]["body"])
    system = payload["messages"][0]["content"]
    assert "Follow these procedures" in system
    assert "Verify identity" in system
    assert "Ask for the order id" in system


def test_workflow_guidance_advances_and_ends(
    client: TestClient, provider_server: dict[str, Any], llm_settings: Settings
) -> None:
    workflow = {
        "nodes": [
            {"id": "trigger_1", "kind": "trigger", "title": "Start", "config": {}},
            {
                "id": "agent_1",
                "kind": "agent",
                "title": "Collect stay dates",
                "config": {"instructions": "Ask for check-in and check-out dates."},
            },
            {
                "id": "agent_2",
                "kind": "agent",
                "title": "Confirm booking",
                "config": {"instructions": "Read the booking back to the caller."},
            },
            {
                "id": "end_1",
                "kind": "end",
                "title": "Close",
                "config": {"message": "Thank you for calling."},
            },
        ],
        "edges": [
            {"id": "e1", "from": "trigger_1", "to": "agent_1"},
            {"id": "e2", "from": "agent_1", "to": "agent_2"},
            {"id": "e3", "from": "agent_2", "to": "end_1"},
        ],
    }
    saved = client.put("/api/v1/agents/hotel-reservation-agent/workflow", json=workflow)
    assert saved.status_code == 200, saved.text

    session = create_session(client)
    first = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "I'd like to book a room."},
    )
    assert first.status_code == 200
    first_system = json.loads(provider_server["requests"][0]["body"])["messages"][0]["content"]
    assert "Collect stay dates" in first_system
    assert "Ask for check-in and check-out dates." in first_system
    assert first.json()["session_status"] == "active"

    second = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "Friday to Sunday."},
    )
    assert second.status_code == 200
    second_system = json.loads(provider_server["requests"][1]["body"])["messages"][0]["content"]
    assert "Confirm booking" in second_system
    assert "Thank you for calling." in second_system
    assert second.json()["session_status"] == "ended"

    closed = client.post(
        f"/api/v1/runtime/sessions/{session['id']}/messages",
        json={"text": "One more thing."},
    )
    assert closed.status_code == 409
