import asyncio

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import get_settings
from app.voice_auth import AssignmentClaims, VoiceAuthError
from app.voice_worker import VoiceWorkerState, _voice_socket


class FakeSocket:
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


def _claims():
    return AssignmentClaims(
        jti="job-1234", worker_id="w1", session_id="s1", workspace_id="ws1",
        generation=1, issued_at=1, expires_at=9999999999,
    )


def _configure(exporter):
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(
        service_name="oneone-voice-worker", environment="test", version="1",
        instance_id="w1", settings=get_settings(), span_exporter=exporter,
    )


def test_rejected_capacity_emits_admission_span_and_uses_parent(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter)
    parent = telemetry.extract_trace_context(
        {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    )
    headers = telemetry.inject_trace_headers(
        {"authorization": "Bearer secret", "x-oneone-voice-proof": "proof"}, context=parent
    )
    socket = FakeSocket(headers, ['{"protocol":"oneone.voice.v1","generation":1,'
                                  '"type":"session.start","session_id":"s1","workspace_id":"ws1"}'])
    state = VoiceWorkerState(engine=None)
    state.admit = lambda item: asyncio.sleep(0, result=False)  # type: ignore[assignment]

    monkeypatch.setattr("app.voice_worker._worker_auth", lambda _ws: True)
    monkeypatch.setattr("app.voice_worker.verify_assignment", lambda *a, **k: _claims())
    monkeypatch.setattr("app.voice_worker.consume_assignment_proof", lambda *a, **k: True)
    monkeypatch.setattr("app.voice_worker.verify_voice_session", lambda *a, **k: True)
    monkeypatch.setattr("app.voice_worker._load_runtime", lambda *a, **k: None)

    asyncio.run(_voice_socket(socket, state))

    # NOTE: telemetry batches span exports, so flush before asserting that the
    # finished admission span is observable.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    spans = {s.name: s for s in exporter.get_finished_spans()}
    admission = spans["voice.worker.admission"]
    assert admission.attributes["outcome"] == "worker_capacity"
    # NOTE: wrapped for the 100-character lint limit; the assertion is the
    # brief's verbatim comparison.
    assert (
        format(admission.get_span_context().trace_id, "032x")
        == "0af7651916cd43dd8448eb211c80319c"
    )


def test_no_worker_span_before_authentication(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter)
    socket = FakeSocket({}, [])
    state = VoiceWorkerState(engine=None)
    monkeypatch.setattr("app.voice_worker._worker_auth", lambda _ws: False)
    asyncio.run(_voice_socket(socket, state))
    # NOTE: flush the batch exporter first, otherwise a stray pre-auth span
    # would still be queued and this negative assertion would pass falsely.
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert exporter.get_finished_spans() == ()


def test_signature_failure_emits_no_worker_span(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter)
    # An attacker-supplied traceparent must never parent a worker span: the
    # proof signature is rejected, so no span may exist at all.
    headers = {
        "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
        "authorization": "Bearer secret",
        "x-oneone-voice-proof": "forged",
    }
    socket = FakeSocket(
        headers,
        ['{"protocol":"oneone.voice.v1","generation":1,'
         '"type":"session.start","session_id":"s1","workspace_id":"ws1"}'],
    )
    state = VoiceWorkerState(engine=None)
    verified = []

    def reject(*args, **kwargs):
        verified.append(args)
        raise VoiceAuthError("bad signature")

    monkeypatch.setattr("app.voice_worker._worker_auth", lambda _ws: True)
    monkeypatch.setattr("app.voice_worker.verify_assignment", reject)

    asyncio.run(_voice_socket(socket, state))

    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert verified  # the forged proof actually reached signature verification
    assert exporter.get_finished_spans() == ()
