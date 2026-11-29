import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlmodel import Session

from app.deepgram_audio import speech_config, stream_deepgram
from app.models import RuntimeSession
from app.provider_models import DEEPGRAM_ENDPOINT, GROQ_ENDPOINT
from tests.test_byok import AGENT, BASE, start


def test_provider_catalogs_and_model_changes_preserve_session_snapshots(
    client, engine, monkeypatch
):
    requests = []
    original_client = httpx.Client
    key = "model-catalog-test-key"

    def catalog(request):
        requests.append((request.url.host, request.url.path, request.headers["Authorization"]))
        if request.url.host == "api.groq.com":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "llama-3.1-8b-instant", "active": True},
                        {"id": "openai/gpt-oss-20b"},
                        {"id": "whisper-large-v3"},
                        {"id": "canopylabs/orpheus-v1-english"},
                        {"id": "retired-chat-model", "active": False},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "stt": [
                    {"canonical_name": "nova-3-general", "streaming": True},
                    {"canonical_name": "flux-general-multi", "streaming": True},
                    {"canonical_name": "nova-2-phonecall", "streaming": False},
                ],
                "tts": [
                    {"canonical_name": "aura-2-asteria-en"},
                    {"canonical_name": "flux-hannah-hi"},
                ],
            },
        )

    def fake_client(*args, **kwargs):
        return original_client(*args, **{**kwargs, "transport": httpx.MockTransport(catalog)})

    monkeypatch.setattr("app.provider_models.httpx.Client", fake_client)
    monkeypatch.setattr("app.provider_connections.public_address", lambda _: "93.184.216.34")
    for provider, field, expected in (
        ("deepgram", "stt", {"nova-3", "flux-general-multi", "flux-general-en"}),
        (
            "deepgram",
            "tts",
            {
                "aura-2-asteria-en",
                "flux-hannah-hi",
                "flux-hannah-en",
                "flux-kit-en",
                "flux-anjali-hi",
                "flux-arjun-hi",
            },
        ),
        ("groq", "llm", {"llama-3.1-8b-instant", "openai/gpt-oss-20b"}),
    ):
        response = client.post(f"{BASE}/model-catalog", json={"provider": provider, "api_key": key})
        response.raise_for_status()
        assert {item["id"] for item in response.json()[field]} == expected
        assert key not in response.text
    assert ("api.deepgram.com", "/v1/models", f"Token {key}") in requests
    assert ("api.groq.com", "/openai/v1/models", f"Bearer {key}") in requests

    groq = client.post(
        BASE,
        json={
            "name": "Groq",
            "kind": "llm",
            "endpoint": GROQ_ENDPOINT,
            "model": "llama-3.1-8b-instant",
            "api_key": key,
        },
    )
    groq.raise_for_status()
    speech = client.post(
        BASE,
        json={
            "name": "Deepgram",
            "kind": "speech",
            "endpoint": DEEPGRAM_ENDPOINT,
            "model": "nova-3",
            "voice": "aura-2-asteria-en",
            "api_key": key,
        },
    )
    speech.raise_for_status()
    groq_id, speech_id = groq.json()["id"], speech.json()["id"]
    client.put(
        f"{BASE}/agents/{AGENT}",
        json={
            "llm_connection_id": groq_id,
            "speech_connection_id": speech_id,
        },
    ).raise_for_status()
    cleared = client.patch(f"/api/v1/agents/{AGENT}", json={"voice_id": ""})
    assert cleared.json()["voice_id"] == ""

    before = start(client)
    client.get(f"{BASE}/{groq_id}/models").raise_for_status()
    client.patch(
        f"{BASE}/{groq_id}/models", json={"model": "openai/gpt-oss-20b"}
    ).raise_for_status()
    client.patch(
        f"{BASE}/{speech_id}/models",
        json={
            "model": "flux-general-multi",
            "voice": "flux-hannah-hi",
        },
    ).raise_for_status()
    assert client.patch(f"{BASE}/{speech_id}/models", json={"model": "whisper"}).status_code == 422
    after = start(client)

    assert speech_config(engine, before, "ws_demo")["model"] == "nova-3"
    selected = speech_config(engine, after, "ws_demo")
    assert selected["model"] == "flux-general-multi"
    assert selected["voice"] == "flux-hannah-hi"
    assert selected["agent_voice"] == ""
    with Session(engine) as session:
        for session_id, model in ((before, "llama-3.1-8b-instant"), (after, "openai/gpt-oss-20b")):
            assert (
                session.get(RuntimeSession, session_id).execution_snapshot["providers"]["llm"][
                    "model"
                ]
                == model
            )


@pytest.mark.parametrize("model", ["nova-2-phonecall", "flux-general-en", "flux-general-multi"])
def test_selected_stt_model_routes_microphone_to_matching_protocol(monkeypatch, model):
    async def run():
        flux = model.startswith("flux-")
        incoming = asyncio.Queue()
        seen_text = []
        opened = []

        class IO:
            async def receive(self):
                return await incoming.get()

            async def send_json(self, event):
                if event["type"] == "audio.ready":
                    assert event["stt_provider"] == f"deepgram-{model}"
                    for _ in range(4):
                        incoming.put_nowait({"type": "websocket.receive", "bytes": bytes(640)})
                elif event["type"] == "assistant.completed":
                    incoming.put_nowait({"type": "websocket.disconnect"})

        class Socket:
            def __init__(self, uri, **_kwargs):
                opened.append(urlsplit(uri))
                self.queue = asyncio.Queue()
                self.sent_audio = False

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                pass

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.queue.get()

            async def send(self, data):
                if isinstance(data, bytes) and not self.sent_audio:
                    self.sent_audio = True
                    assert len(data) == (2560 if flux else 640)
                    if flux:
                        await self.queue.put(
                            json.dumps(
                                {
                                    "type": "TurnInfo",
                                    "event": "EndOfTurn",
                                    "transcript": "Test call",
                                }
                            )
                        )
                    else:
                        await self.queue.put(
                            json.dumps(
                                {
                                    "type": "Results",
                                    "is_final": True,
                                    "speech_final": True,
                                    "channel": {"alternatives": [{"transcript": "Test call"}]},
                                }
                            )
                        )

        async def turns(_engine, _session, _workspace, text, **_kwargs):
            seen_text.append(text)
            yield {"type": "assistant.completed", "session_status": "active"}

        monkeypatch.setattr("app.deepgram_audio.connect", Socket)
        monkeypatch.setattr("app.deepgram_audio.public_address", lambda _: "93.184.216.34")
        monkeypatch.setattr("app.deepgram_audio.build_silero_gate", lambda: None)
        monkeypatch.setattr(
            "app.deepgram_audio.load_payload",
            lambda *_: {
                "transcript": [],
                "turn_count": 0,
            },
        )
        await asyncio.wait_for(
            stream_deepgram(
                IO(),
                None,
                "session",
                "workspace",
                {"key": "mock", "model": model},
                turn_runner=turns,
            ),
            timeout=2,
        )
        assert seen_text == ["Test call"]
        (listen,) = [url for url in opened if url.path.endswith("/listen")]
        query = parse_qs(listen.query)
        assert query["model"] == [model]
        assert listen.path == ("/v2/listen" if flux else "/v1/listen")
        if flux:
            assert "language" not in query
            assert "endpointing" not in query
        else:
            assert query["language"] == ["en"]

    asyncio.run(run())
