"""Preview can use model/speech fixtures, not external business integrations."""

import asyncio
import json
import socket
from collections import Counter

import httpx
import pytest
from sqlmodel import Session, select

from app import runtime, tools
from app.core.config import get_settings
from app.models import Tool, ToolCall, WebhookDeliveryJob
from tests.conftest import DEMO_WORKSPACE_ID
from tests.test_byok import AGENT, BASE, ORIGIN, create_connection, ticket
from tests.test_runtime import create_session
from tests.test_voice_hangup import _install
from tests.test_webhook_delivery import _add_endpoint

TOOL_ID = "tool_preview_fixture_lookup"
TOOL_NAME = "preview_fixture_lookup"
TOOL_URL = "https://integration.example.test/check"
TOOL_SECRET = "synthetic-tool-key"
SUBSCRIPTION = "preview_fixture_wildcard"
NAMED_SUBSCRIPTION = "preview_fixture_named"
EVENTS = ["conversation.started", "conversation.ended", "tool.succeeded", "tool.failed"]


def _snapshot(engine):
    with Session(engine) as session:
        counts = {}
        for key in (TOOL_ID, "tool_end_call"):
            tool = session.get(Tool, key)
            counts[key] = (tool.usage_count, tool.error_count, tool.last_called_at)
        return (
            counts,
            len(session.exec(select(ToolCall)).all()),
            Counter(
                (job.endpoint_id, job.event)
                for job in session.exec(
                    select(WebhookDeliveryJob).where(
                        WebhookDeliveryJob.endpoint_id.in_([SUBSCRIPTION, NAMED_SUBSCRIPTION])
                    )
                )
            ),
        )


@pytest.fixture
def preview_dependencies(engine, monkeypatch):
    network = []
    notifications = []

    def forbid_network(*args, **kwargs):
        pytest.fail("Preview safety tests must not perform real DNS or connect")

    monkeypatch.setattr(socket, "getaddrinfo", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def deny_ip(dial, sock, address):
        if sock.family != socket.AF_UNIX:
            pytest.fail("Preview safety tests must not perform a real network connection")
        return dial(sock, address)

    monkeypatch.setattr(socket.socket, "connect", lambda sock, a: deny_ip(real_connect, sock, a))
    monkeypatch.setattr(
        socket.socket, "connect_ex", lambda sock, a: deny_ip(real_connect_ex, sock, a)
    )

    def transport_handler(request):
        network.append(request)
        assert request.url == TOOL_URL
        assert request.headers["Authorization"] == f"Bearer {TOOL_SECRET}"
        return httpx.Response(200, json={"reply": "fixture service accepted"})

    monkeypatch.setattr(
        tools, "PublicProviderTransport", lambda: httpx.MockTransport(transport_handler)
    )

    def expected_url(url):
        assert url == TOOL_URL

    monkeypatch.setattr(tools, "_ensure_allowed_url", expected_url)
    monkeypatch.setattr("app.webhook_delivery.publish_enqueued", notifications.append)
    installation = get_settings().model_copy(
        update=dict(
            allow_installation_llm=True,
            llm_base_url="https://llm.example.test",
            llm_model="synthetic-purpose-only",
            llm_api_key="fake-model-secret",
        )
    )
    monkeypatch.setattr(runtime, "get_settings", lambda: installation)

    with Session(engine) as session:
        session.add(
            Tool(
                id=TOOL_ID,
                workspace_id=DEMO_WORKSPACE_ID,
                name=TOOL_NAME,
                kind="webhook",
                method="POST",
                endpoint=TOOL_URL,
                auth_type="bearer",
                auth_secret=TOOL_SECRET,
            )
        )
        session.commit()
    for endpoint_id, events in [(SUBSCRIPTION, ["*"]), (NAMED_SUBSCRIPTION, EVENTS)]:
        _add_endpoint(
            engine, endpoint_id=endpoint_id, workspace_id=DEMO_WORKSPACE_ID, events=events
        )
    return network, notifications


def _fake_completion(monkeypatch, *names, expected_preview=True, refusals=True):
    seen = []

    def complete(payload, _settings, on_delta=None):
        advertised = {
            item["function"]["name"]: item["function"] for item in payload.get("tools", [])
        }
        if expected_preview:
            assert not advertised.keys() - {"end_call"}
            if "end_call" in advertised:
                assert advertised["end_call"]["parameters"] == {
                    "type": "object",
                    "properties": {"reason": {"type": "string", "maxLength": 200}},
                    "additionalProperties": False,
                }
                assert advertised["end_call"]["description"].startswith("End this local Preview")
            assert "External tools are off in this preview" in payload["messages"][0]["content"]
        else:
            assert TOOL_NAME in advertised
        seen.append(payload["model"])
        last = payload["messages"][-1]
        if last["role"] != "tool":
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": f"fixture_call_{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": "{}"},
                    }
                    for index, name in enumerate(names)
                ],
            }
        actual_results = [
            json.loads(message["content"])
            for message in payload["messages"]
            if message["role"] == "tool"
        ]
        if refusals:
            assert len(actual_results) == len(names)
            assert all("unavailable in Preview" in result["error"] for result in actual_results)
            result = "I did not contact the external service."
        elif expected_preview:
            assert actual_results == [{"action": "end_call", "reason": "completed"}]
            result = "This local preview is finished."
        else:
            assert actual_results == [{"reply": "fixture service accepted"}]
            result = "The fixture service accepted the request."
        if on_delta:
            on_delta(result)
        return {"content": result}

    monkeypatch.setattr(runtime, "_post_completion", complete)
    return seen


def _wait_reply(websocket):
    while True:
        message = websocket.receive()
        assert message["type"] != "websocket.close", message
        if not message.get("text"):
            continue
        payload = json.loads(message["text"])
        assert payload["type"] != "error", payload
        if payload["type"] == "assistant.completed":
            return payload


def _block_tool_execution(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Interactive Preview attempted live tool execution or secret preparation")

    monkeypatch.setattr(runtime, "execute_tool", unexpected)
    monkeypatch.setattr(tools, "_prepare_request", unexpected)
    monkeypatch.setattr(tools, "unseal", unexpected)


def _assert_clean_end(client, runtime_id, *, transcript_contains):
    detail = client.get(f"/api/v1/runtime/sessions/{runtime_id}").json()
    assert detail["preview"] is True and detail["status"] == "ended"
    assert detail["ended_at"] and detail["turn_count"] == 1
    assert any(transcript_contains in item["text"] for item in detail["transcript"])


@pytest.mark.parametrize("transport", ["http", "text", "disconnect"])
def test_preview_refuses_external_tools_and_delivery(
    client, engine, monkeypatch, preview_dependencies, transport
):
    network, notifications = preview_dependencies
    before = _snapshot(engine)
    seen = _fake_completion(monkeypatch, TOOL_NAME, "transfer_to_human", "unassigned_tool")
    _block_tool_execution(monkeypatch)
    created = create_session(client, preview=True)
    assert _snapshot(engine) == before
    path = f"/api/v1/runtime/sessions/{created['id']}"
    if transport != "http":
        with client.websocket_connect(
            f"{path}/stream", headers=ORIGIN.copy(), subprotocols=ticket(client, created["id"])
        ) as websocket:
            assert websocket.receive_json()["type"] == "session.ready"
            websocket.send_json({"type": "user_message", "text": "Check the fixture account."})
            reply = _wait_reply(websocket)
            if transport == "text":
                websocket.send_json({"type": "end"})
                assert websocket.receive_json()["type"] == "session.ended"
    else:
        response = client.post(f"{path}/messages", json={"text": "Check the fixture account."})
        assert response.status_code == 200, response.text
        reply = response.json()
        assert client.post(f"{path}/end", json={"outcome": "Preview ended"}).status_code == 200
    assert reply["tool_calls"] == [] and reply["session_status"] == "active"
    assert len(seen) == 2  # Preview still contacts the configured model (a fake here).
    _assert_clean_end(client, created["id"], transcript_contains="did not contact")
    assert _snapshot(engine) == before
    assert not network and not notifications


def test_preview_audio_accepts_voice_transport_without_tool_side_effects(
    client, engine, monkeypatch, preview_dependencies
):
    from app import deepgram_audio

    network, notifications = preview_dependencies
    llm = create_connection(client)
    speech = create_connection(client, "speech", "synthetic-speech")
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={"llm_connection_id": llm["id"], "speech_connection_id": speech["id"]},
    ).raise_for_status()
    before = _snapshot(engine)
    seen = _fake_completion(monkeypatch, TOOL_NAME)
    _block_tool_execution(monkeypatch)
    actual_turn_events = deepgram_audio.turn_events
    _install(monkeypatch, terminal=False)  # Fake speech transport only.
    monkeypatch.setattr(deepgram_audio, "turn_events", actual_turn_events)
    created = create_session(client, preview=True)
    path = f"/api/v1/runtime/sessions/{created['id']}"
    with client.websocket_connect(
        f"{path}/audio", headers=ORIGIN.copy(), subprotocols=ticket(client, created["id"], "audio")
    ) as websocket:
        assert websocket.receive_json()["type"] == "audio.ready"
        # Exercise the actual audio turn bridge with the transcript control, not a physical mic.
        websocket.send_json({"type": "user_message", "text": "Check the fixture account."})
        reply = _wait_reply(websocket)
        assert reply["tool_calls"] == [] and reply["session_status"] == "active"
        websocket.send_json({"type": "end", "outcome": "Preview ended"})
        while websocket.receive()["type"] != "websocket.close":
            pass
    _assert_clean_end(client, created["id"], transcript_contains="did not contact")
    assert len(seen) == 2 and all(model == "test-model" for model in seen)
    assert _snapshot(engine) == before
    assert not network and not notifications


def test_preview_local_end_is_real_without_production_tool_records(
    client, engine, monkeypatch, preview_dependencies
):
    network, notifications = preview_dependencies
    before = _snapshot(engine)
    _fake_completion(monkeypatch, "end_call", refusals=False)
    _block_tool_execution(monkeypatch)

    def no_configurable_validation(*args, **kwargs):
        pytest.fail("Preview End must not invoke the workspace schema validator")

    monkeypatch.setattr(tools, "Draft202012Validator", no_configurable_validation)
    with Session(engine) as session:
        local = session.get(Tool, "tool_end_call")
        local.description = "Workspace-defined fixture description."
        local.parameters = {"type": "array"}
        session.add(local)
        session.commit()
    created = create_session(client, preview=True)
    response = client.post(
        f"/api/v1/runtime/sessions/{created['id']}/messages", json={"text": "Finish the preview."}
    )
    assert response.status_code == 200, response.text
    reply = response.json()
    (event,) = reply["tool_calls"]
    assert event["name"] == "end_call" and event["status"] == "success"
    assert event["call_id"] == 0 and event["result"]["action"] == "end_call"
    _assert_clean_end(client, created["id"], transcript_contains="local preview is finished")
    assert _snapshot(engine) == before
    assert not network and not notifications


@pytest.mark.parametrize(
    "arguments",
    [
        {"unexpected": True},
        {"reason": ["not text"]},
        {"reason": "x" * 201},
    ],
)
def test_preview_local_end_rejects_other_fields_types_and_lengths(arguments):
    tool = Tool(id="fake", workspace_id="fake", kind="system", name="end_call")
    with pytest.raises(tools.ToolArgumentError, match="Preview End"):
        tools.run_preview_end_call(tool, arguments)


@pytest.mark.parametrize("changes", ["webhook_name", "disabled_after_start"])
def test_preview_end_never_uses_nonlocal_or_disabled_tool(
    client, engine, monkeypatch, preview_dependencies, changes
):
    network, notifications = preview_dependencies
    if changes == "webhook_name":
        with Session(engine) as session:
            local = session.get(Tool, "tool_end_call")
            local.kind = "webhook"
            local.method = "POST"
            local.endpoint = TOOL_URL
            session.add(local)
            session.commit()
    created = create_session(client, preview=True)
    if changes == "disabled_after_start":
        with Session(engine) as session:
            local = session.get(Tool, "tool_end_call")
            local.status = "disabled"
            session.add(local)
            # Preview must not need the external tool's pinned live row either.
            external = session.get(Tool, TOOL_ID)
            external.status = "disabled"
            session.add(external)
            session.commit()
    before = _snapshot(engine)
    _fake_completion(monkeypatch, "end_call")
    _block_tool_execution(monkeypatch)
    path = f"/api/v1/runtime/sessions/{created['id']}"
    response = client.post(f"{path}/messages", json={"text": "Finish the fixture."})
    assert response.status_code == 200, response.text
    assert response.json()["tool_calls"] == [] and response.json()["session_status"] == "active"
    assert client.post(f"{path}/end", json={"outcome": "Preview ended"}).status_code == 200
    assert _snapshot(engine) == before
    assert not network and not notifications


def test_published_channel_and_tools_test_keep_live_contract_under_mock_transport(
    client, engine, monkeypatch, preview_dependencies
):
    network, notifications = preview_dependencies
    before = _snapshot(engine)
    llm = create_connection(client)
    client.put(
        f"{BASE}/agents/support-triage-agent", json={"llm_connection_id": llm["id"]}
    ).raise_for_status()
    published = client.post("/api/v1/agents/support-triage-agent/publish", json={})
    assert published.status_code == 201, published.text
    _fake_completion(monkeypatch, TOOL_NAME, expected_preview=False, refusals=False)
    headers = {"Origin": "https://oneone.dev"}
    public = "/api/v1/public/channels/web/sessions"
    body = client.post(public, json={}, headers=headers)
    assert body.status_code == 201, body.text
    path = f"{public}/{body.json()['session_id']}"
    delivered = client.post(f"{path}/messages", json={"text": "Check account."}, headers=headers)
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["tool_calls"][0]["status"] == "success"
    assert client.post(f"{path}/end", headers=headers).status_code == 200
    tested = client.post(f"/api/v1/tools/{TOOL_ID}/test", json={"arguments": {}})
    assert tested.status_code == 200, tested.text
    assert tested.json()["status"] == "success"
    after = _snapshot(engine)
    assert after[0][TOOL_ID][0] == before[0][TOOL_ID][0] + 2
    assert after[1] == before[1] + 2 and len(network) == 2
    assert notifications
    for subscriber in (SUBSCRIPTION, NAMED_SUBSCRIPTION):
        assert after[2][subscriber, "conversation.started"] == 1
        assert after[2][subscriber, "conversation.ended"] == 1
        assert after[2][subscriber, "tool.succeeded"] == 2


def test_published_phone_runtime_keeps_tools_and_webhooks_without_dialing(
    client, engine, monkeypatch, preview_dependencies
):
    from app.call_control import _start_call_session
    from app.core.db import TenantSession
    from app.models import Agent

    network, _ = preview_dependencies
    llm = create_connection(client)
    client.put(f"{BASE}/agents/{AGENT}", json={"llm_connection_id": llm["id"]}).raise_for_status()
    published = client.post(f"/api/v1/agents/{AGENT}/publish", json={})
    assert published.status_code == 201, published.text
    _fake_completion(monkeypatch, TOOL_NAME, expected_preview=False, refusals=False)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        agent = session.get(Agent, AGENT)
        active = _start_call_session(session, agent, from_number="Synthetic caller")
        assert not active.preview and active.release_id == published.json()["id"]
        assert active.channel == "Phone"
        reply = runtime.process_message(session, active, agent, "Check account.")
        assert reply.tool_calls[0].status == "success"
        runtime.end_session(session, active)
    assert len(network) == 1
    jobs = _snapshot(engine)[2]
    for event in ("conversation.started", "conversation.ended", "tool.succeeded"):
        assert jobs[SUBSCRIPTION, event] == 1
        assert jobs[NAMED_SUBSCRIPTION, event] == 1


@pytest.mark.parametrize("with_pipecat", [False, True], ids=["worker-thread", "pipecat"])
def test_voice_worker_reloads_persisted_preview_policy(
    client, engine, monkeypatch, preview_dependencies, with_pipecat
):
    from app.runtime_stream import turn_events
    from app.voice_ownership import finish_assignment
    from app.voice_registry import release_voice_session, verify_voice_session
    from tests.test_voice_workers import assign, guard_for

    if with_pipecat:
        pytest.importorskip("pipecat")
        from app.voice_pipeline import pipecat_turn_events

        bridge = pipecat_turn_events
    else:
        bridge = turn_events

    network, notifications = preview_dependencies
    before = _snapshot(engine)
    _fake_completion(monkeypatch, TOOL_NAME)
    _block_tool_execution(monkeypatch)
    created = create_session(client, preview=True)
    admission = assign(engine, created["id"])
    guard = guard_for(created["id"], admission)
    check_commit = guard.check_commit
    commits = []

    def observe_commit(session, active):
        check_commit(session, active)
        commits.append((active.preview, active.voice_worker_id, active.voice_generation))

    monkeypatch.setattr(guard, "check_commit", observe_commit)

    async def run():
        return [
            event
            async for event in bridge(
                engine, created["id"], DEMO_WORKSPACE_ID, "Check account.", guard=guard
            )
        ]

    try:
        events = asyncio.run(run())
        (reply,) = [item for item in events if item["type"] == "assistant.completed"]
        assert not reply["tool_calls"]
        assert commits == [(True, admission.worker_id, admission.generation)]
        ended = finish_assignment(
            engine,
            created["id"],
            DEMO_WORKSPACE_ID,
            admission.worker_id,
            admission.generation,
            "Preview ended",
        )
        assert ended["status"] == "ended"
    finally:
        release_voice_session(created["id"], admission.worker_id, admission.generation)
    assert not verify_voice_session(created["id"], admission.worker_id, admission.generation)
    _assert_clean_end(client, created["id"], transcript_contains="did not contact")
    assert _snapshot(engine) == before
    assert not network and not notifications
