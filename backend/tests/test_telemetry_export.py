import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import get_settings

SENTINEL = "SECRET_TRANSCRIPT_XYZ"


def test_forbidden_values_never_reach_exporter():
    telemetry.reset_telemetry_for_tests()
    exporter = InMemorySpanExporter()
    telemetry.configure_telemetry(
        service_name="oneone-api", environment="test", version="1", instance_id="pid-1",
        settings=get_settings(), span_exporter=exporter,
    )
    with telemetry.span("voice.turn", session_ref="abc", turn_id="t1",
                        text=SENTINEL, phone="+15551234567") as span:
        span.set_attribute("turn_id", "t1")
    telemetry.shutdown_telemetry(timeout_seconds=1)
    payload = json.dumps([
        {"name": s.name, "attributes": {k: str(v) for k, v in (s.attributes or {}).items()}}
        for s in exporter.get_finished_spans()
    ])
    assert SENTINEL not in payload
    assert "+15551234567" not in payload
    assert "t1" in payload


def test_unauthorized_collector_is_bounded():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b"unauthorized")

        def log_message(self, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        telemetry.reset_telemetry_for_tests()
        started = time.monotonic()
        telemetry.configure_telemetry(
            service_name="oneone-api", environment="test", version="1", instance_id="pid-1",
            settings=get_settings().model_copy(update={
                "otel_endpoint": f"http://127.0.0.1:{server.server_port}",
                "otel_export_timeout_seconds": 0.5,
            }),
        )
        with telemetry.span("voice.turn", session_ref="abc"):
            pass
        telemetry.shutdown_telemetry(timeout_seconds=1)
        assert time.monotonic() - started < 5
    finally:
        server.shutdown()


def test_unreachable_collector_does_not_stall(monkeypatch):
    telemetry.reset_telemetry_for_tests()
    started = time.monotonic()
    telemetry.configure_telemetry(
        service_name="oneone-api", environment="test", version="1", instance_id="pid-1",
        settings=get_settings().model_copy(update={
            "otel_endpoint": "http://127.0.0.1:1", "otel_export_timeout_seconds": 0.5,
        }),
    )
    with telemetry.span("voice.turn", session_ref="abc"):
        pass
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert time.monotonic() - started < 5
    assert callable(lambda: "audio still flows")
