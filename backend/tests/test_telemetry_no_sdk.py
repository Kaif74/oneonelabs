"""Telemetry must stay a safe no-op when the OpenTelemetry SDK is absent.

A deployment with only the OpenTelemetry API installed (or no OpenTelemetry
package at all) still runs voice turns, which instantiate ``Context()`` and
``Link(...)`` and open per-turn spans. Those fallbacks must be real,
instantiable objects rather than ``typing.Any``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]

_SCRIPT = r"""
import sys
from importlib.abc import MetaPathFinder

blocked = tuple(sys.argv[1:])


class BlockImports(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        for prefix in blocked:
            if fullname == prefix or fullname.startswith(prefix + "."):
                raise ImportError(f"blocked {fullname}")
        return None


sys.meta_path.insert(0, BlockImports())

from app import telemetry

assert telemetry.TracerProvider is None
assert telemetry.MeterProvider is None

context = telemetry.Context()
link = telemetry.Link(None)
with telemetry.span("voice.turn", context=context, links=[link]) as span:
    assert span.is_recording() is False
    assert span.get_span_context() is None

headers = telemetry.inject_trace_headers({"x-test": "1"}, context=context)
assert headers == {"x-test": "1"}
traceparent = "00-" + "0" * 32 + "-" + "0" * 16 + "-01"
extracted = telemetry.extract_trace_context({"traceparent": traceparent})
assert extracted is not None
"""


@pytest.mark.parametrize(
    "blocked",
    [
        ("opentelemetry.sdk", "opentelemetry.exporter"),
        ("opentelemetry",),
    ],
    ids=["sdk-absent", "api-absent"],
)
def test_telemetry_without_sdk_is_instantiable_noop(blocked):
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT, *blocked],
        cwd=_BACKEND_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr or result.stdout
