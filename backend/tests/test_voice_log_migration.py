import asyncio
import io
import json
import pathlib

from app.core.config import get_settings
from app.logging_setup import configure_logging
from app.voice_gateway import relay_voice_session

VOICE_MODULES = (
    "app/voice_gateway.py",
    "app/voice_worker.py",
    "app/runtime_stream.py",
    "app/voice_recovery.py",
)


def test_voice_modules_emit_no_raw_identifier_or_exception_text():
    root = pathlib.Path(__file__).resolve().parents[1]
    for name in VOICE_MODULES:
        text = (root / name).read_text(encoding="utf-8")
        assert "logger.exception" not in text, name
        assert "session_id=%s" not in text, name
        assert "workspace_id=%s" not in text, name
        assert "logger.warning(\"voice worker" not in text, name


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
