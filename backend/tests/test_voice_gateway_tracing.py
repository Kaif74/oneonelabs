import asyncio

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from websockets.exceptions import WebSocketException

from app import telemetry
from app.core.config import get_settings
from app.voice_auth import AssignmentClaims
from app.voice_gateway import VoiceAdmissionError, _handshake_headers, relay_voice_session
from app.voice_protocol import SessionAccepted
from app.voice_worker import VoiceWorkerState, _voice_socket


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


# ---------------------------------------------------------------------------
# End-to-end trace continuity: one real handshake from the gateway relay into
# the worker must let both admission spans share a single trace id, including
# across a retried connect attempt.
# ---------------------------------------------------------------------------


class AcceptedWorker:
    """Fake private worker that accepts the assignment, then closes."""

    def __init__(self):
        self.sent = []
        self._recv_count = 0

    async def send(self, payload):
        self.sent.append(payload)

    async def recv(self):
        self._recv_count += 1
        if self._recv_count == 1:
            return SessionAccepted(
                generation=1, worker_id="w1", capacity=1, active=1
            ).model_dump_json()
        raise WebSocketException("worker closed")

    async def close(self):
        return None


class FakeConnect:
    """Async-context-manager stand-in for the worker websocket connect."""

    def __init__(self, worker):
        self._worker = worker

    async def __aenter__(self):
        return self._worker

    async def __aexit__(self, *_exc):
        return False


class WorkerSocket:
    """Minimal server-side websocket stand-in for ``_voice_socket``."""

    def __init__(self, headers, messages):
        self.headers = headers
        self.scope = {"subprotocols": ["oneone.voice.v1"]}
        self._messages = list(messages)
        self.sent = []
        self.closed = None

    async def accept(self, subprotocol=None):
        return None

    async def receive_text(self):
        return self._messages.pop(0)

    async def send_text(self, text):
        self.sent.append(text)

    async def send_bytes(self, data):
        self.sent.append(data)

    async def receive(self):
        return {"type": "websocket.disconnect"}

    async def close(self, code=1000):
        self.closed = code


def _worker_claims():
    return AssignmentClaims(
        jti="job-1234", worker_id="w1", session_id="s1", workspace_id="ws1",
        generation=1, issued_at=1, expires_at=9999999999,
    )


def _run_gateway_to_handshake(monkeypatch, *, fail_first_connect):
    """Relay one session to the handshake and return the private hop headers."""

    calls = {"connect": 0}
    captured = {}

    class Worker:
        worker_id = "w1"
        draining = False
        active = 0
        capacity = 1

    class Admission:
        worker_id = "w1"
        generation = 1
        url = "ws://unused"

    monkeypatch.setattr("app.voice_gateway.list_workers", lambda **kw: [Worker()])
    monkeypatch.setattr("app.voice_gateway.admit_voice_session", lambda *a, **k: Admission())
    monkeypatch.setattr("app.voice_gateway.sign_assignment", lambda *a, **k: "proof")
    monkeypatch.setattr("app.voice_gateway.bind_assignment", lambda *a, **k: None)
    monkeypatch.setattr("app.voice_gateway.generation_floor", lambda *a, **k: 1)
    monkeypatch.setattr("app.voice_gateway.release_voice_session", lambda *a, **k: None)
    monkeypatch.setattr("app.voice_gateway.finish_assignment", lambda *a, **k: None)

    def fake_connect(url, **kwargs):
        calls["connect"] += 1
        if fail_first_connect and calls["connect"] == 1:
            raise OSError("down")
        captured["headers"] = kwargs["additional_headers"]
        return FakeConnect(AcceptedWorker())

    monkeypatch.setattr("app.voice_gateway.connect", fake_connect)

    # No explicit context: the gateway must propagate the ambient admission span.
    asyncio.run(relay_voice_session(FakeBrowser(), None, "s1", "ws1"))
    return captured["headers"]


def _run_worker_handshake(monkeypatch, headers):
    """Feed the gateway headers into the worker and reach its admission span."""

    # websockets lowercases header names; mirror that so the worker reads the
    # proof and traceparent exactly as it would over the wire.
    normalized = {str(key).lower(): value for key, value in headers.items()}
    socket = WorkerSocket(
        normalized,
        ['{"protocol":"oneone.voice.v1","generation":1,'
         '"type":"session.start","session_id":"s1","workspace_id":"ws1"}'],
    )
    state = VoiceWorkerState(engine=None)
    # Reject at capacity so the worker returns right after the admission span
    # closes, without starting the audio pipeline.
    state.admit = lambda item: asyncio.sleep(0, result=False)  # type: ignore[assignment]

    monkeypatch.setattr("app.voice_worker._worker_auth", lambda _ws: True)
    monkeypatch.setattr("app.voice_worker.verify_assignment", lambda *a, **k: _worker_claims())
    monkeypatch.setattr("app.voice_worker.consume_assignment_proof", lambda *a, **k: True)
    monkeypatch.setattr("app.voice_worker.verify_voice_session", lambda *a, **k: True)
    monkeypatch.setattr("app.voice_worker._load_runtime", lambda *a, **k: None)

    asyncio.run(_voice_socket(socket, state))


def _shared_trace_ids(monkeypatch, *, fail_first_connect):
    exporter = InMemorySpanExporter()
    _configure(exporter, monkeypatch)
    headers = _run_gateway_to_handshake(monkeypatch, fail_first_connect=fail_first_connect)
    _run_worker_handshake(monkeypatch, headers)
    # NOTE: telemetry batches span exports, so flush before reading both spans.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    spans = {s.name: s for s in exporter.get_finished_spans()}
    gateway = spans["voice.gateway.admission"]
    worker = spans["voice.worker.admission"]
    return (
        format(gateway.get_span_context().trace_id, "032x"),
        format(worker.get_span_context().trace_id, "032x"),
    )


def test_gateway_and_worker_share_one_admission_trace(monkeypatch):
    gateway_trace, worker_trace = _shared_trace_ids(monkeypatch, fail_first_connect=False)
    assert len(gateway_trace) == 32
    assert gateway_trace != "0" * 32
    assert worker_trace == gateway_trace


def test_retried_gateway_attempt_still_shares_the_admission_trace(monkeypatch):
    gateway_trace, worker_trace = _shared_trace_ids(monkeypatch, fail_first_connect=True)
    assert gateway_trace != "0" * 32
    assert worker_trace == gateway_trace
