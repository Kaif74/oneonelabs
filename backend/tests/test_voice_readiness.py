"""Voice-preview readiness: distinct, actionable reasons before the microphone.

The preview must not request microphone access and then fail with a generic
"speech connection is unavailable" when the real gap is the LLM. These tests
pin the first blocking reason and the reply-language instruction.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.models import ProviderConnection
from tests.test_byok import AGENT, BASE, create_connection


@pytest.fixture
def provider_http(monkeypatch):
    """Pin provider host resolution so endpoint validation is deterministic."""

    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    return []


def _readiness(client, agent_id: str = AGENT) -> dict:
    response = client.get(f"/api/v1/runtime/voice-readiness?agent_id={agent_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _bind(client, *, llm: str | None = None, speech: str | None = None) -> None:
    body = {}
    if llm is not None:
        body["llm_connection_id"] = llm
    if speech is not None:
        body["speech_connection_id"] = speech
    response = client.put(f"{BASE}/agents/{AGENT}", json=body)
    assert response.status_code == 200, response.text


def test_unbound_agent_reports_the_missing_llm(client, provider_http):
    body = _readiness(client)
    assert body["ready"] is False
    assert body["code"] == "llm_missing"
    assert "LLM connection" in body["detail"]


def test_missing_speech_is_reported_after_the_llm(client, provider_http):
    llm = create_connection(client, "llm")
    _bind(client, llm=llm["id"])
    body = _readiness(client)
    assert body["ready"] is False
    assert body["code"] == "speech_missing"
    assert body["llm_model"] == "test-model"


def test_bound_connections_are_ready_and_report_the_model(client, provider_http):
    llm = create_connection(client, "llm")
    speech = create_connection(client, "speech")
    _bind(client, llm=llm["id"], speech=speech["id"])
    body = _readiness(client)
    assert body["ready"] is True
    assert body["code"] is None
    assert body["llm_connection_id"] == llm["id"]
    assert body["speech_connection_id"] == speech["id"]
    assert body["llm_model"] == "test-model"


def test_unusable_assigned_speech_is_reported_distinctly(
    client, engine, monkeypatch, provider_http
):
    from app.core.config import get_settings

    monkeypatch.setenv("ONEONE_ALLOW_LOCAL_AUDIO", "true")
    monkeypatch.setattr("app.voice_readiness.audio_available", lambda _: True)
    get_settings.cache_clear()
    llm = create_connection(client, "llm")
    speech = create_connection(client, "speech")
    _bind(client, llm=llm["id"], speech=speech["id"])
    # The binding points at a connection that no longer exists.
    with Session(engine) as session:
        record = session.get(ProviderConnection, speech["id"])
        assert record is not None
        session.delete(record)
        session.commit()

    body = _readiness(client)
    assert body["ready"] is False
    assert body["code"] == "speech_unavailable"


def test_reply_language_reaches_the_system_prompt():
    from app.models import Agent
    from app.runtime import _provider_messages

    agent = Agent(
        id="agent_lang",
        workspace_id="ws_demo",
        name="Polyglot",
        language="Hindi",
    )
    messages = _provider_messages(agent, [], [])
    assert messages[0]["role"] == "system"
    assert "Reply in Hindi" in messages[0]["content"]


def test_blank_language_adds_no_instruction():
    from app.models import Agent
    from app.runtime import _provider_messages

    agent = Agent(id="agent_blank", workspace_id="ws_demo", name="Plain", language="")
    messages = _provider_messages(agent, [], [])
    assert "Reply in" not in messages[0]["content"]


def test_voice_playback_report_is_conversation_data():
    from app.models import Agent
    from app.runtime import _provider_messages

    agent = Agent(id="agent_voice", workspace_id="ws_demo", name="Voice")
    heard = "A distinctive phrase from the previous reply."
    messages = _provider_messages(
        agent,
        [{"role": "user", "text": "Can you repeat that?"}],
        [],
        delivery_note=heard,
    )
    assert heard not in messages[0]["content"]
    assert "Do not repeat an action or booking" in messages[0]["content"]
    assert messages[1] == {"role": "assistant", "content": f"Voice playback report: {heard}"}
    assert messages[-1] == {"role": "user", "content": "Can you repeat that?"}


def test_installation_llm_passes_preflight_and_socket_admission(client, monkeypatch, provider_http):
    from app.core.config import get_settings
    from app.deepgram_audio import VoiceClose
    from tests.test_byok import ORIGIN, start, ticket

    monkeypatch.setenv("ONEONE_ALLOW_INSTALLATION_LLM", "true")
    monkeypatch.setenv("ONEONE_LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("ONEONE_LLM_MODEL", "installation-model")
    get_settings.cache_clear()
    speech = create_connection(client, "speech")
    _bind(client, speech=speech["id"])

    async def stream(io, *_args, **_kwargs):
        await io.send_json({"type": "audio.ready"})
        return VoiceClose(reason="ended")

    monkeypatch.setattr("app.deepgram_audio.stream_deepgram", stream)
    readiness = _readiness(client)
    assert readiness["ready"]
    assert readiness["llm_model"] == "installation-model"
    session_id = start(client)
    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/audio",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id, "audio"),
    ) as socket:
        assert socket.receive_json()["type"] == "audio.ready"


def test_disabled_audio_reports_not_ready(client, monkeypatch, provider_http):
    from app.core.config import get_settings

    llm = create_connection(client)
    speech = create_connection(client, "speech")
    _bind(client, llm=llm["id"], speech=speech["id"])
    monkeypatch.setenv("ONEONE_AUDIO_ENABLED", "false")
    get_settings.cache_clear()

    body = _readiness(client)
    assert not body["ready"]
    assert body["code"] == "audio_disabled"
    assert body["llm_model"] == "test-model"


def test_revoked_bound_model_does_not_show_installation_default_when_audio_is_off(
    client, monkeypatch, provider_http,
):
    from app.core.config import get_settings

    monkeypatch.setenv("ONEONE_ALLOW_INSTALLATION_LLM", "true")
    monkeypatch.setenv("ONEONE_LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("ONEONE_LLM_MODEL", "unused-installation-default")
    get_settings.cache_clear()
    llm = create_connection(client)
    _bind(client, llm=llm["id"])
    client.post(f"{BASE}/{llm['id']}/revoke").raise_for_status()

    before = _readiness(client)
    assert before["code"] == "llm_unavailable" and before["llm_model"] is None
    monkeypatch.setenv("ONEONE_AUDIO_ENABLED", "false")
    get_settings.cache_clear()
    disabled = _readiness(client)
    assert disabled["code"] == "audio_disabled" and disabled["llm_model"] is None


def test_readiness_model_is_scoped_to_each_workspace_and_not_the_agent_default(
    client, engine, provider_http,
):
    from tests.conftest import ACME_WORKSPACE_ID

    alpha = create_connection(client)
    _bind(client, llm=alpha["id"])
    assert _readiness(client)["llm_model"] == "test-model"

    client.post(
        "/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID},
    ).raise_for_status()
    assert client.get(f"/api/v1/runtime/voice-readiness?agent_id={AGENT}").status_code == 404
    agent = client.post(
        "/api/v1/agents", json={"name": "Fictional beta", "llm_model": "Stale Qwen"},
    )
    agent.raise_for_status()
    agent_id = agent.json()["id"]
    beta = create_connection(client)
    with Session(engine) as session:
        record = session.get(ProviderConnection, beta["id"])
        assert record is not None
        record.model = "lab/beta-12b"
        session.commit()
    client.put(
        f"{BASE}/agents/{agent_id}", json={"llm_connection_id": beta["id"]},
    ).raise_for_status()
    assert _readiness(client, agent_id)["llm_model"] == "lab/beta-12b"


def test_preview_socket_reports_only_the_pinned_model_requested_for_completed_reply(
    client, engine, monkeypatch, provider_http,
):
    from tests.test_byok import ORIGIN, start, ticket

    sent = []

    def complete(payload, settings, on_delta):
        sent.append(payload["model"])
        return {"content": "Synthetic reply", "model": "never-echo-provider-payload"}

    monkeypatch.setattr("app.runtime._post_completion", complete)
    llm = create_connection(client)
    _bind(client, llm=llm["id"])
    session_id = start(client)

    # The draft assignment changed after this preview captured its snapshot.
    with Session(engine) as session:
        record = session.get(ProviderConnection, llm["id"])
        assert record is not None
        record.model = "next-configured-alias"
        session.commit()
    assert _readiness(client)["llm_model"] == "next-configured-alias"

    with client.websocket_connect(
        f"/api/v1/runtime/sessions/{session_id}/stream",
        headers=ORIGIN.copy(),
        subprotocols=ticket(client, session_id),
    ) as socket:
        ready = socket.receive_json()
        assert ready["type"] == "session.ready"
        assert "preview_requested_model" not in ready["session"]
        socket.send_json({"type": "user_message", "text": "A synthetic question"})
        for _ in range(5):
            reply = socket.receive_json()
            if reply["type"] == "assistant.completed":
                break
        else:
            pytest.fail("No completed preview reply")
        assert reply["preview_requested_model"] == "test-model"
        assert reply["session_id"] == session_id
        assert sent == ["test-model"]
        assert "never-echo-provider-payload" not in str(reply)
        socket.send_json({"type": "end"})
        assert socket.receive_json()["type"] == "session.ended"

    ordinary = client.post("/api/v1/runtime/sessions", json={"agent_id": AGENT, "preview": False})
    ordinary.raise_for_status()
    ordinary_id = ordinary.json()["id"]
    reply = client.post(
        f"/api/v1/runtime/sessions/{ordinary_id}/messages", json={"text": "Fixture"},
    )
    reply.raise_for_status()
    assert "preview_requested_model" not in reply.json()
    assert sent == ["test-model", "next-configured-alias"]


def test_preview_model_labels_do_not_render_urls_or_credentials():
    from app.model_labels import preview_model_label

    assert preview_model_label("org/qwen3-8b:fp16") == "org/qwen3-8b:fp16"
    assert preview_model_label("https://provider.invalid/model") is None
    assert preview_model_label("sk-fictional-key-xyz") is None
    assert preview_model_label("arbitrary-credential", api_key="arbitrary-credential") is None


def test_bound_model_label_excludes_own_custom_credential_or_unreadable_ciphertext(
    client, engine, provider_http,
):
    credential = "SyntheticCustomWorkspaceMarker42"
    llm = create_connection(client, key=credential)
    speech = create_connection(client, "speech")
    _bind(client, llm=llm["id"], speech=speech["id"])
    path = f"/api/v1/runtime/voice-readiness?agent_id={AGENT}"

    def read():
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        assert credential not in response.text
        payload = response.json()
        assert payload["ready"] is True and payload["code"] is None
        return payload

    assert read()["llm_model"] == "test-model"
    with Session(engine) as session:
        record = session.get(ProviderConnection, llm["id"])
        assert record is not None
        record.model = "lab/" + credential
        session.commit()
    assert read()["llm_model"] is None

    with Session(engine) as session:
        record = session.get(ProviderConnection, llm["id"])
        assert record is not None
        record.model = "lab/other-model"
        record.credentials_encrypted = "unreadable-synthetic-ciphertext"
        session.commit()
    assert read()["llm_model"] is None
