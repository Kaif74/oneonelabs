import asyncio

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import get_settings
from app.voice_gateway import VoiceAdmissionError, _handshake_headers, relay_voice_session


class FakeBrowser:
    def __init__(self):
        self.headers = {}
        self.sent = []
        self.closed = None

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self, code=1000):
        self.closed = code


def _configure(exporter, monkeypatch):
    monkeypatch.setenv("ONEONE_VOICE_WORKER_SECRET", "test-voice-secret")
    get_settings.cache_clear()
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(
        service_name="oneone-api", environment="test", version="1", instance_id="pid-1",
        settings=get_settings(), span_exporter=exporter,
    )


def test_handshake_headers_carry_admission_traceparent(monkeypatch):
    _configure(InMemorySpanExporter(), monkeypatch)
    ctx = telemetry.extract_trace_context(
        {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    )
    headers = _handshake_headers(get_settings(), proof="p", output_rate=16000, context=ctx)
    assert headers["traceparent"].startswith("00-0af7651916cd43dd8448eb211c80319c-")
    assert headers["X-OneOne-Output-Rate"] == "16000"
    assert headers["Authorization"] == "Bearer test-voice-secret"
    assert headers["X-OneOne-Voice-Proof"] == "p"
    assert headers["X-OneOne-Playback-Feedback"] == "1"


def test_admission_failure_emits_parent_span(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter, monkeypatch)

    def fail(*args, **kwargs):
        raise VoiceAdmissionError("no_workers")

    monkeypatch.setattr("app.voice_gateway.list_workers", lambda **kw: [])
    monkeypatch.setattr("app.voice_gateway.admit_voice_session", fail)
    asyncio.run(relay_voice_session(FakeBrowser(), None, "s1", "ws1"))
    # NOTE: telemetry batches span exports, so flush before asserting that the
    # finished admission span is observable.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    span = {s.name: s for s in exporter.get_finished_spans()}["voice.gateway.admission"]
    assert span.attributes["outcome"] == "no_workers"


def test_public_browser_traceparent_is_not_trusted(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter, monkeypatch)
    monkeypatch.setattr("app.voice_gateway.list_workers", lambda **kw: [])
    monkeypatch.setattr(
        "app.voice_gateway.admit_voice_session",
        lambda *a, **k: (_ for _ in ()).throw(VoiceAdmissionError("no_workers")),
    )
    browser = FakeBrowser()
    browser.headers = {
        "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    }
    asyncio.run(relay_voice_session(browser, None, "s1", "ws1"))
    # NOTE: telemetry batches span exports, so flush before reading the span.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    span = {s.name: s for s in exporter.get_finished_spans()}["voice.gateway.admission"]
    assert format(span.get_span_context().trace_id, "032x") != "0af7651916cd43dd8448eb211c80319c"


def test_each_retry_is_an_attempt_span(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter, monkeypatch)

    class Worker:
        worker_id = "w1"
        draining = False
        active = 0
        capacity = 1

    class Second(Worker):
        worker_id = "w2"

    class Admission:
        worker_id = "w1"
        generation = 1
        url = "ws://unused"

    monkeypatch.setattr("app.voice_gateway.list_workers", lambda **kw: [Worker(), Second()])
    monkeypatch.setattr("app.voice_gateway.admit_voice_session", lambda *a, **k: Admission())
    monkeypatch.setattr("app.voice_gateway.sign_assignment", lambda *a, **k: "proof")
    monkeypatch.setattr("app.voice_gateway.bind_assignment", lambda *a, **k: None)
    monkeypatch.setattr("app.voice_gateway.generation_floor", lambda *a, **k: 1)
    monkeypatch.setattr("app.voice_gateway.release_voice_session", lambda *a, **k: None)

    def connect(*args, **kwargs):
        raise OSError("down")

    monkeypatch.setattr("app.voice_gateway.connect", connect)
    asyncio.run(relay_voice_session(FakeBrowser(), None, "s1", "ws1"))
    # NOTE: telemetry batches span exports, so flush before counting finished
    # spans.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    names = [s.name for s in exporter.get_finished_spans()]
    assert names.count("voice.gateway.admission.attempt") == 3
    assert names.count("voice.gateway.admission") == 1
