import asyncio
import io
import json

from app.core.config import get_settings
from app.logging_setup import configure_logging
from app.voice_gateway import relay_voice_session


class FakeBrowser:
    async def send_json(self, payload):
        return None

    async def close(self, code=1000):
        return None


def _records(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_admission_failure_log_is_structured_and_redacted(monkeypatch):
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    monkeypatch.setenv("ONEONE_VOICE_WORKER_SECRET", "test-voice-secret")
    get_settings.cache_clear()
    monkeypatch.setattr("app.voice_gateway.list_workers", lambda **kw: [])

    def explode(*args, **kwargs):
        raise RuntimeError("SECRET_ERROR_TEXT")

    monkeypatch.setattr("app.voice_gateway.admit_voice_session", explode)
    asyncio.run(relay_voice_session(FakeBrowser(), None, "s_SENTINEL", "ws_SENTINEL"))

    text = stream.getvalue()
    record = [r for r in _records(stream) if r["event"] == "voice.gateway.admission.failed"][-1]
    assert record["reason"] == "unexpected"
    assert record["session_ref"] and record["session_ref"] != "s_SENTINEL"
    assert "ws_SENTINEL" not in text
    assert "SECRET_ERROR_TEXT" not in text
