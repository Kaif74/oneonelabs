import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from app.core.db import TenantSession
from app.models import ProviderConnection, ProviderEvent
from app.provider_connections import _VERIFY_SLOTS
from app.security import decrypt_secret

_BASE = "/api/v1/provider-connections"
_PATH = f"{_BASE}/verify-and-connect"
_KEY = "synthetic-provider-test-key-never-valid"
_OPENAI = {"provider": "openai", "api_key": _KEY}
_PUBLIC_IP = "93.184.216.34"


def _answer(model, *, content="Ready.", finish="stop", tool_calls=None):
    return {
        "model": model,
        "choices": [
            {
                "message": {"role": "assistant", "content": content, "tool_calls": tool_calls},
                "finish_reason": finish,
            }
        ],
    }


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    """Run the real app and DNS-pinning transport; no socket can dial a provider."""
    captured = SimpleNamespace(requests=[], respond=None, looked_up=[])

    def public_address(host):
        captured.looked_up.append(host)
        return _PUBLIC_IP

    async def handle(_transport, request):
        captured.requests.append(request)
        if captured.respond is not None:
            return await captured.respond(request)
        body = json.loads(request.content)
        return httpx.Response(200, json=_answer(body["model"]))

    def unexpected_sync_request(*_args):
        raise AssertionError("Unexpected synchronous provider network request")

    monkeypatch.setattr("app.provider_network.public_address", public_address)
    monkeypatch.setattr("app.provider_connections.public_address", public_address)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected_sync_request)
    return captured


def _snapshot(engine):
    with Session(engine) as session:
        return (
            set(session.exec(select(ProviderConnection.id)).all()),
            set(session.exec(select(ProviderEvent.id)).all()),
        )


@pytest.mark.parametrize(
    ("request_body", "host", "post_path", "provider_model", "name"),
    [
        (_OPENAI, "api.openai.com", "/v1/chat/completions", "gpt-4o-mini", "OpenAI"),
        (
            {"provider": "groq", "api_key": _KEY},
            "api.groq.com",
            "/openai/v1/chat/completions",
            "llama-3.3-70b-versatile",
            "Groq",
        ),
        (
            {**_OPENAI, "model": "gpt-4o", "name": "My text model"},
            "api.openai.com",
            "/v1/chat/completions",
            "gpt-4o",
            "My text model",
        ),
    ],
)
def test_verify_then_save_exact_model(
    client, engine, wire, request_body, host, post_path, provider_model, name
):
    response = client.post(_PATH, json=request_body)
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert _KEY not in response.text
    result = response.json()
    assert result["verification"] == {
        "state": "verified",
        "capability": "llm",
        "mode": "inference",
        "model": provider_model,
    }
    connection = result["connection"]
    assert connection["name"] == name
    assert connection["kind"] == "llm"
    assert connection["model"] == provider_model
    assert connection["status"] == "connected"
    assert connection["has_credentials"] is True
    assert "credentials_encrypted" not in connection
    with Session(engine) as session:
        row = session.get(ProviderConnection, connection["id"])
        assert row.workspace_id == "ws_demo"
        assert row.credentials_encrypted != _KEY
        assert decrypt_secret(row.credentials_encrypted) == _KEY
        saved_events = session.exec(
            select(ProviderEvent).where(ProviderEvent.connection_id == row.id)
        ).all()
        assert {e.action for e in saved_events} == {"created", "verified:llm_inference"}
        assert {e.workspace_id for e in saved_events} == {"ws_demo"}

    [outbound] = wire.requests
    assert wire.looked_up == [host]
    assert outbound.method == "POST"
    assert outbound.url.scheme == "https"
    assert outbound.url.host == _PUBLIC_IP
    assert outbound.url.path == post_path
    assert outbound.headers["Host"] == host
    assert outbound.extensions["sni_hostname"] == host
    assert outbound.headers["Authorization"] == f"Bearer {_KEY}"
    assert outbound.headers["Accept-Encoding"] == "identity"
    assert json.loads(outbound.content) == {
        "model": provider_model,
        "messages": [{"role": "user", "content": "Reply with the word ready."}],
        "max_tokens": 64,
        "temperature": 0.2,
        "stream": False,
    }


def test_only_registered_enabled_presets_advertise_verification(client, monkeypatch, wire):
    monkeypatch.setenv("ONEONE_PROVIDER_ALLOWED_HOSTS", '["api.groq.com","api.deepgram.com"]')
    from app.core.config import get_settings

    get_settings.cache_clear()
    infos = {p["id"]: p for p in client.get(f"{_BASE}/catalog").json()["providers"]}
    assert set(infos) == {"groq", "deepgram"}
    assert infos["groq"]["verify_and_connect"] is True
    assert infos["groq"]["default_model"] == "llama-3.3-70b-versatile"
    assert infos["deepgram"]["verify_and_connect"] is False
    assert infos["deepgram"]["default_model"] is None
    for body, expected in (
        (_OPENAI, "provider_disabled"),
        ({**_OPENAI, "provider": "deepgram"}, None),
    ):
        response = client.post(_PATH, json=body)
        assert response.status_code == 422, response.text
        if expected:
            assert response.json()["detail"]["code"] == expected
    assert wire.looked_up == []
    assert wire.requests == []


def test_rejected_request_body_does_not_echo_secrets_or_dial(client, wire):
    for payload in (
        {**_OPENAI, "endpoint": "https://example.invalid/"},
        {**_OPENAI, "workspace_id": "ws_acme"},
        {**_OPENAI, _KEY: "accidentally pasted as a field name"},
        {**_OPENAI, "api_key": _KEY + "\nwrong"},
    ):
        denied = client.post(_PATH, json=payload)
        assert denied.status_code == 422, denied.text
        assert _KEY not in denied.text
    assert wire.looked_up == []
    assert wire.requests == []


def test_only_interactive_admin_and_owner_can_verify(client, viewer_client, anonymous_client, wire):
    assert anonymous_client.post(_PATH, json=_OPENAI).status_code == 401
    assert viewer_client.post(_PATH, json=_OPENAI).status_code == 403
    for data in (
        {"name": "scoped"},
        {"name": "legacy", "key_type": "role", "role": "admin"},
    ):
        key = client.post("/api/v1/auth/api-keys", json=data)
        assert key.status_code == 201, key.text
        auth = {"Authorization": f"Bearer {key.json()['secret']}"}
        assert client.post(_PATH, json=_OPENAI, headers=auth).status_code == 403
    assert wire.requests == []
    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    assert switched.status_code == 200
    verified = client.post(_PATH, json=_OPENAI)
    assert verified.status_code == 201, verified.text
    [outbound] = wire.requests
    assert outbound.headers["Authorization"] == f"Bearer {_KEY}"
    connection_id = verified.json()["connection"]["id"]
    assert connection_id in {row["id"] for row in client.get(_BASE).json()}
    assert any(
        row["connection_id"] == connection_id for row in client.get(f"{_BASE}/events").json()
    )
    assert (
        client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_demo"}).status_code == 200
    )
    assert connection_id not in {row["id"] for row in client.get(_BASE).json()}
    assert all(
        row["connection_id"] != connection_id for row in client.get(f"{_BASE}/events").json()
    )
    assert client.post(f"{_BASE}/{connection_id}/rotate", json={"api_key": _KEY}).status_code == 404


@pytest.mark.parametrize(
    ("upstream", "status", "code"),
    [
        (307, 502, "provider_unavailable"),
        (400, 422, "provider_model_unavailable"),
        (401, 422, "provider_auth_rejected"),
        (403, 422, "provider_auth_rejected"),
        (404, 422, "provider_model_unavailable"),
        (429, 429, "provider_rate_limited"),
        (503, 502, "provider_unavailable"),
    ],
)
def test_provider_error_no_retry_redirect_or_persistence(
    client, engine, wire, upstream, status, code
):
    before = _snapshot(engine)

    async def respond(_request):
        return httpx.Response(
            upstream,
            json={"error": _KEY},
            headers={"Location": "https://example.invalid/", "Retry-After": "999"},
        )

    wire.respond = respond
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    assert _KEY not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    if upstream == 429:
        assert response.headers["Retry-After"] == "300"
    assert len(wire.requests) == 1
    assert _snapshot(engine) == before


def test_model_catalog_or_account_access_success_is_not_inference(
    client, engine, monkeypatch, wire
):
    def legacy_request(_transport, request):
        assert request.method == "GET"
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", legacy_request)
    configured = client.post(
        _BASE,
        json={
            "name": "Existing legacy connection",
            "kind": "llm",
            "endpoint": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key": _KEY,
        },
    )
    assert configured.status_code == 201
    tested = client.post(f"{_BASE}/{configured.json()['id']}/test")
    assert tested.status_code == 200 and tested.json()["status"] == "connected"
    before = _snapshot(engine)

    async def respond(_request):
        return httpx.Response(404, json={"error": "No inference permission for this model"})

    wire.respond = respond
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "provider_model_unavailable"
    assert _snapshot(engine) == before


@pytest.mark.parametrize(
    ("answer", "good"),
    [
        (_answer("gpt-4o-mini-2024-07-18"), True),
        (_answer("gpt-4o"), False),
        (_answer("gpt-4o-mini-other"), False),
        (_answer("gpt-4o-mini", content=""), False),
        (_answer("gpt-4o-mini", finish="length"), False),
        (_answer("gpt-4o-mini", tool_calls=[{"id": "inert-test"}]), False),
        ({"data": [{"id": "gpt-4o-mini"}]}, False),
    ],
)
def test_only_complete_text_for_compatible_model_verifies(client, wire, answer, good):
    async def respond(_request):
        return httpx.Response(200, json=answer)

    wire.respond = respond
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == (201 if good else 502), response.text
    if not good:
        assert response.json()["detail"]["code"] == "provider_invalid_response"


def test_response_body_bound(client, engine, wire):
    before = _snapshot(engine)
    stream = SimpleNamespace(closed=False)

    class Oversized(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(5):
                yield b"x" * 4096
            raise AssertionError("Probe has already exceeded its read limit")

        async def aclose(self):
            stream.closed = True

    async def respond(_request):
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Oversized())

    wire.respond = respond
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "provider_invalid_response"
    assert stream.closed
    assert _snapshot(engine) == before


def test_total_deadline_cancels_slow_reply(client, engine, monkeypatch, wire):
    monkeypatch.setattr("app.provider_verification._DEADLINE_SECONDS", 0.05)
    closed = SimpleNamespace(value=False)
    before = _snapshot(engine)

    class SlowReply(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            await asyncio.Event().wait()

        async def aclose(self):
            closed.value = True

    async def respond(_request):
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=SlowReply())

    wire.respond = respond
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == 504, response.text
    assert response.json()["detail"]["code"] == "provider_timeout"
    assert closed.value
    assert _snapshot(engine) == before


def test_no_dial_if_endpoint_is_not_public(client, engine, monkeypatch, wire):
    before = _snapshot(engine)

    def nonpublic_dns(_host):
        raise ValueError("no public address")

    monkeypatch.setattr("app.provider_network.public_address", nonpublic_dns)
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "provider_unavailable"
    assert wire.requests == []
    assert _snapshot(engine) == before


def test_workspace_rate_limit_prevents_provider_access(client, monkeypatch, wire):
    def fake_limit(key, limit, window):
        assert (key, limit, window) == ("provider-verify:ws_demo", 6, 60)
        raise HTTPException(429, "Unavailable", headers={"Retry-After": "21"})

    monkeypatch.setattr("app.provider_connections.shared_limit", fake_limit)
    response = client.post(_PATH, json=_OPENAI)
    assert response.status_code == 429, response.text
    assert response.json()["detail"]["code"] == "verification_busy"
    assert response.headers["Retry-After"] == "21"
    assert wire.requests == []


def test_concurrency_cap_prevents_provider_access(client, wire):
    for _ in range(4):
        assert _VERIFY_SLOTS.acquire(blocking=False)
    try:
        response = client.post(_PATH, json=_OPENAI)
        assert response.status_code == 429, response.text
        assert response.json()["detail"]["code"] == "verification_busy"
        assert wire.requests == []
    finally:
        for _ in range(4):
            _VERIFY_SLOTS.release()


def test_connection_and_audit_are_not_committed_if_database_write_fails(client, engine, wire):
    before = _snapshot(engine)

    def fail(session, _context, _instances):
        if any(isinstance(row, ProviderEvent) for row in session.new):
            raise SQLAlchemyError("simulated connection write failure")

    event.listen(TenantSession, "before_flush", fail)
    try:
        response = client.post(_PATH, json=_OPENAI)
        assert response.status_code == 503, response.text
        assert response.json()["detail"]["code"] == "verification_unavailable"
        assert "simulated connection write failure" not in response.text
    finally:
        event.remove(TenantSession, "before_flush", fail)
    assert len(wire.requests) == 1
    assert _snapshot(engine) == before
