"""Deterministic local receiver for the webhook worker smoke test.

A disposable worker container mounts this module and runs it as ``__main__``. It
starts a loopback HTTP receiver that signs nothing itself; it only records the
delivered body and headers to an audit file and answers 503 while a gate file
exists so the smoke test can prove retries reuse the stable delivery id. It then
starts the real Celery worker for the ``webhooks`` queue. It never contacts an
external receiver.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.celery_app import celery_app


def _audit(record: dict) -> None:
    path = os.getenv("ONEONE_TEST_WEBHOOK_AUDIT_FILE", "")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


class _Receiver(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        gate = os.getenv("ONEONE_TEST_WEBHOOK_GATE_FILE", "")
        blocked = bool(gate) and Path(gate).exists()
        status = 503 if blocked else 200
        _audit(
            {
                "status": status,
                "body": body,
                "delivery": self.headers.get("X-OneOne-Delivery", ""),
                "event": self.headers.get("X-OneOne-Event", ""),
                "event_id": self.headers.get("X-OneOne-Event-Id", ""),
                "signature": self.headers.get("X-OneOne-Signature", ""),
            }
        )
        payload = b'{"received":true}' if not blocked else b'{"retry":true}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:  # noqa: A002
        return


def _start_receiver() -> None:
    port = int(os.getenv("ONEONE_TEST_WEBHOOK_RECEIVER_PORT", "9099"))
    server = ThreadingHTTPServer(("127.0.0.1", port), _Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _audit({"status": 0, "body": "", "delivery": "", "event": "receiver_ready"})


if __name__ == "__main__":
    _start_receiver()
    celery_app.worker_main(
        [
            "worker",
            "--loglevel=WARNING",
            "--queues=webhooks",
            "--concurrency=1",
            "--prefetch-multiplier=1",
        ]
    )
