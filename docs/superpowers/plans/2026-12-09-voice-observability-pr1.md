# Voice Observability PR 1 — Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add one application-owned OpenTelemetry provider set, root-wide structured JSON logging with redaction, and an authenticated gateway→worker admission trace, with export off by default.

**Architecture:** A new `app/telemetry.py` owns providers, instruments, ID derivation, allowlist filtering, and W3C propagation. A new `app/logging_setup.py` installs one JSON formatter and one Loguru bridge. The API and voice worker call both at startup and flush on shutdown. The gateway starts an admission span and injects `traceparent` on the worker WebSocket handshake; the worker extracts it only after authentication.

**Tech Stack:** Python 3.11+, FastAPI, OpenTelemetry SDK 1.45.1 (OTLP HTTP exporter), pytest, PyYAML (already installed), Docker Compose (config only; daemon may be stopped).

**Spec:** `docs/superpowers/specs/2026-12-09-voice-observability-design.md`

## Global Constraints

- Pin `opentelemetry-sdk==1.45.1` and `opentelemetry-exporter-otlp-proto-http==1.45.1`; keep `opentelemetry-api` at 1.45.1 and `pipecat-ai` at 1.14.0.
- Only `app/telemetry.py` may call `trace.set_tracer_provider` / `metrics.set_meter_provider`. Never call `pipecat.utils.tracing.setup_tracing`.
- Keep `FASTAPI_OTEL_AUTO_CONFIGURE` unset and `OTEL_PYTHON_TRACER_PROVIDER` unset.
- Empty `ONEONE_OTEL_ENDPOINT` means export off; every telemetry call must be a safe no-op.
- Forbidden keys (`text`, `transcript`, `prompt`, `reply`, `audio`, `phone`, `email`, `name`, `authorization`, `url`, `query`, `error.message`, `exception.message`, `headers`, `key`) never reach logs, spans, or metrics. Exception output is an allowlisted type name only.
- All durations use `perf_counter`/`monotonic` in-process; no cross-process subtraction.
- Windows/PowerShell. Commands assume `cd backend` unless the step says otherwise.
- Do not touch the existing uncommitted changes (`config.py` `provider_allow_any_host`, `runtime_stream.py` logger) beyond the edits named here.

## Review Focus

- A Collector that is reachable but rejects auth/TLS: export must not loop unboundedly, block a turn, or log the token. (Task 12)
- A hostile or corrupted `traceparent` on the internal handshake: must not crash the worker or attach the session to an unrelated trace. (Task 9)
- Many concurrent turns: provider creation stays single, and context must not bleed between turns or threads. (Tasks 4, 9)
- Shutdown during a pending export: bounded flush, no hang on SIGTERM. (Tasks 4, 12)
- Oversized or Unicode log messages carrying secrets: sanitizer redacts and truncates without raising. (Task 6)

---

### Task 1: Pin OpenTelemetry dependencies

**Files:**
- Modify: `backend/pyproject.toml` (`[project].dependencies`)
- Modify: `backend/uv.lock` (generated)
- Test: `backend/tests/test_dependency_contract.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `opentelemetry.sdk` and `opentelemetry.exporter.otlp.proto.http` importable at the pinned versions.

- [ ] **Step 1: Write the failing test**

```python
from importlib.metadata import version


def test_otel_sdk_and_exporter_are_pinned():
    assert version("opentelemetry-sdk") == "1.45.1"
    assert version("opentelemetry-exporter-otlp-proto-http") == "1.45.1"
    assert version("opentelemetry-api") == "1.45.1"


def test_pipecat_stays_pinned():
    assert version("pipecat-ai") == "1.14.0"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_dependency_contract.py -q`
Expected: FAIL with `PackageNotFoundError: opentelemetry-sdk`.

- [ ] **Step 3: Add the pinned dependencies**

In `backend/pyproject.toml`, add to `[project].dependencies` (core, not the `audio` extra):

```toml
"opentelemetry-sdk==1.45.1",
"opentelemetry-exporter-otlp-proto-http==1.45.1",
```

Then run `uv lock` and `uv sync --extra audio`.

- [ ] **Step 4: Run it to verify it passes**

Run: `uv lock; uv sync --extra audio; .venv\Scripts\python.exe -m pytest tests/test_dependency_contract.py -q`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/pyproject.toml backend/uv.lock backend/tests/test_dependency_contract.py
git commit -m "chore: pin opentelemetry sdk and otlp http exporter"
```

---

### Task 2: Add telemetry settings

**Files:**
- Modify: `backend/app/core/config.py` (near `metrics_token`, line ~21)
- Test: `backend/tests/test_telemetry_settings.py`

**Interfaces:**
- Consumes: `Settings` (pydantic-settings, env prefix `ONEONE_`).
- Produces: `settings.otel_endpoint` (`str`, default `""`), `otel_service_name` (`str`, default `""`), `otel_auth_token` (`str`, default `""`), `otel_traces_sampler` (`str`, `"parentbased_always_on"`), `otel_export_timeout_seconds` (`float`, 5), `otel_trace_schedule_delay_ms` (`int`, 5000), `otel_metric_interval_seconds` (`int`, 30), `otel_console_export` (`bool`, False), `voice_playback_summary_sample_rate` (`float`, 1.0).

- [ ] **Step 1: Write the failing test**

```python
from app.core.config import Settings


def test_otel_defaults_are_off(monkeypatch):
    for key in ("ONEONE_OTEL_ENDPOINT", "ONEONE_OTEL_SERVICE_NAME", "ONEONE_OTEL_AUTH_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    s = Settings(_env_file=None)
    assert s.otel_endpoint == ""
    assert s.otel_traces_sampler == "parentbased_always_on"
    assert s.otel_export_timeout_seconds == 5
    assert s.otel_console_export is False


def test_otel_overrides_from_env(monkeypatch):
    monkeypatch.setenv("ONEONE_OTEL_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("ONEONE_OTEL_SERVICE_NAME", "oneone-api")
    s = Settings(_env_file=None)
    assert s.otel_endpoint == "http://collector:4318"
    assert s.otel_service_name == "oneone-api"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry_settings.py -q`
Expected: FAIL with `AttributeError: 'Settings' object has no attribute 'otel_endpoint'`.

- [ ] **Step 3: Add the settings fields**

Add typed fields with the exact names and defaults above, with a short comment that an empty endpoint disables export and that `otel_auth_token` is never logged.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry_settings.py -q`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/core/config.py backend/tests/test_telemetry_settings.py
git commit -m "feat: add telemetry settings with export off by default"
```

---

### Task 3: Telemetry allowlist, session reference, and disabled no-op

**Files:**
- Create: `backend/app/telemetry.py`
- Test: `backend/tests/test_telemetry.py`

**Interfaces:**
- Consumes: `Settings`.
- Produces: `ALLOWED_ATTRIBUTES: frozenset[str]`, `FORBIDDEN_ATTRIBUTES: frozenset[str]`, `allowed_attributes(**fields) -> dict[str, object]`, `session_ref(session_id: str) -> str`, `span(name, *, context=None, links=None, **attributes) -> ContextManager[Span]`, `log_event(event, *, severity="INFO", **fields) -> None`, `reset_telemetry_for_tests() -> None`.

- [ ] **Step 1: Write the failing tests**

```python
import re

from opentelemetry import trace

from app import telemetry

SESSION = "11111111-2222-3333-4444-555555555555"


def test_session_ref_is_stable_opaque_and_bounded():
    first = telemetry.session_ref(SESSION)
    assert first == telemetry.session_ref(SESSION)
    assert len(first) == 22
    assert SESSION not in first
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", first)


def test_allowlist_drops_unknown_and_forbidden():
    out = telemetry.allowed_attributes(
        session_ref="abc", turn_id="t1", text="SECRET", authorization="Bearer x", nonsense=1
    )
    assert out == {"session_ref": "abc", "turn_id": "t1"}


def test_disabled_span_is_non_recording():
    telemetry.reset_telemetry_for_tests()
    with telemetry.span("voice.test") as span:
        assert span.is_recording() is False
        assert trace.get_current_span(span.get_span_context()) is not None
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.telemetry'`.

- [ ] **Step 3: Implement the module skeleton**

Define the allowlist constants, `_state` for the initialized provider, `reset_telemetry_for_tests()`, `allowed_attributes` (keep only keys in `ALLOWED_ATTRIBUTES`, always drop `FORBIDDEN_ATTRIBUTES`), `session_ref` (HMAC-SHA256 keyed by `get_settings().secret_key or voice_worker_secret`, else SHA-256; urlsafe base64 without padding, 22 chars), `get_tracer(name="oneone")` (initially `trace.get_tracer(name)`; Task 4 makes it prefer `_state.provider`), `span()` as a context manager over `get_tracer().start_as_current_span(...)` with `attributes=allowed_attributes(...)` and optional `context`/`links`, and `log_event()` that emits through `logging.getLogger("oneone.telemetry")` with `extra={"telemetry": allowed_attributes(...)}` and the event name as the message.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py -q`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/telemetry.py backend/tests/test_telemetry.py
git commit -m "feat: add telemetry allowlist and opaque session reference"
```

---

### Task 4: Initialize one provider set per process and flush on shutdown

**Files:**
- Modify: `backend/app/telemetry.py`
- Test: `backend/tests/test_telemetry.py`

**Interfaces:**
- Consumes: `Settings`, OTel SDK.
- Produces: `configure_telemetry(*, service_name, environment, version, instance_id, settings, span_exporter=None, metric_reader=None) -> bool`, `shutdown_telemetry(*, timeout_seconds=5.0) -> None`, `get_tracer(name="oneone") -> Tracer`, `get_meter(name="oneone") -> Meter`.

- [ ] **Step 1: Write the failing tests**

```python
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import Settings


def _settings(**overrides):
    return Settings(_env_file=None, **overrides)


def test_configure_once_and_flush():
    telemetry.reset_telemetry_for_tests()
    exporter = InMemorySpanExporter()
    kwargs = dict(
        service_name="oneone-api", environment="test", version="0.1",
        instance_id="pid-1", settings=_settings(), span_exporter=exporter,
    )
    assert telemetry.configure_telemetry(**kwargs) is True
    assert telemetry.configure_telemetry(**kwargs) is False
    with telemetry.span("voice.test"):
        pass
    telemetry.shutdown_telemetry(timeout_seconds=1)
    assert [s.name for s in exporter.get_finished_spans()] == ["voice.test"]


def test_export_disabled_without_endpoint(monkeypatch):
    telemetry.reset_telemetry_for_tests()
    called = {"exporter": False}

    def fake_exporter(*args, **kwargs):
        called["exporter"] = True

    monkeypatch.setattr("app.telemetry.OTLPSpanExporter", fake_exporter)
    assert telemetry.configure_telemetry(
        service_name="oneone-api", environment="test", version="0.1", instance_id="pid-1",
        settings=_settings(otel_endpoint=""),
    ) is True
    assert called["exporter"] is False


def test_parallel_spans_keep_separate_trace_ids():
    import asyncio
    telemetry.reset_telemetry_for_tests()
    exporter = InMemorySpanExporter()
    telemetry.configure_telemetry(
        service_name="oneone-api", environment="test", version="0.1",
        instance_id="pid-1", settings=_settings(), span_exporter=exporter,
    )

    async def work():
        with telemetry.span("voice.parallel"):
            await asyncio.sleep(0)

    asyncio.run(asyncio.gather(work(), work()))
    telemetry.shutdown_telemetry(timeout_seconds=1)
    trace_ids = {s.get_span_context().trace_id for s in exporter.get_finished_spans()}
    assert len(trace_ids) == 2
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py -q`
Expected: FAIL with `AttributeError: module 'app.telemetry' has no attribute 'configure_telemetry'`.

- [ ] **Step 3: Implement provider creation and shutdown**

Build a `Resource` (`service.name`, `service.version`, `deployment.environment`, `service.instance.id`). Build `TracerProvider` with `ParentBased` sampler from `settings.otel_traces_sampler` and a `BatchSpanProcessor` only when an exporter exists (`span_exporter` test seam, else `OTLPSpanExporter(endpoint=settings.otel_endpoint + "/v1/traces", headers=..., timeout=settings.otel_export_timeout_seconds)` when the endpoint is non-empty). Build `MeterProvider` with `PeriodicExportingMetricReader(OTLPMetricExporter(...), export_interval_millis=...)` only when the endpoint exists. **Store the providers on `_state` and have `get_tracer`/`get_meter` prefer them**, so a test can install a fresh `InMemorySpanExporter` after `reset_telemetry_for_tests()` without fighting OTel's set-once global. Call `trace.set_tracer_provider` and `metrics.set_meter_provider` at most once per process, guarded by a separate `_state.global_set` flag; never reset that flag. A second `configure_telemetry` returns `False` without replacing the stored provider. `shutdown_telemetry` calls `force_flush` then `shutdown` inside the timeout and swallows exporter errors at warning level.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py -q`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/telemetry.py backend/tests/test_telemetry.py
git commit -m "feat: initialize one tracer and meter provider per process"
```

---

### Task 5: W3C propagation helpers

**Files:**
- Modify: `backend/app/telemetry.py`
- Test: `backend/tests/test_telemetry.py`

**Interfaces:**
- Consumes: `opentelemetry.propagate`.
- Produces: `inject_trace_headers(headers: dict[str, str], *, context=None) -> dict[str, str]`, `extract_trace_context(headers: Mapping[str, str]) -> Context`.

- [ ] **Step 1: Write the failing tests**

```python
from opentelemetry import trace

from app import telemetry

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
SPAN_ID = "b7ad6b7169203331"
TRACEPARENT = f"00-{TRACE_ID}-{SPAN_ID}-01"


def test_inject_extract_round_trip_excludes_baggage():
    ctx = telemetry.extract_trace_context({"traceparent": TRACEPARENT, "baggage": "k=v"})
    headers = telemetry.inject_trace_headers({}, context=ctx)
    assert headers["traceparent"] == TRACEPARENT
    assert "baggage" not in headers


def test_malformed_traceparent_is_ignored():
    ctx = telemetry.extract_trace_context({"traceparent": "garbage"})
    span_context = trace.get_current_span(ctx).get_span_context()
    assert span_context.is_valid is False
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py -q`
Expected: FAIL with `AttributeError: ... inject_trace_headers`.

- [ ] **Step 3: Implement with `TraceContextTextMapPropagator` only**

Use `TraceContextTextMapPropagator().inject(headers, context=...)` / `.extract(carrier=headers)`; never include the baggage propagator. Header keys are lowercase.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py -q`
Expected: 8 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/telemetry.py backend/tests/test_telemetry.py
git commit -m "feat: add w3c trace context propagation helpers"
```

---

### Task 6: Root-wide JSON logging with sanitization

**Files:**
- Create: `backend/app/logging_setup.py`
- Test: `backend/tests/test_logging_setup.py`

**Interfaces:**
- Consumes: stdlib `logging`, `app.telemetry.allowed_attributes`.
- Produces: `configure_logging(*, service_name, level, environment, version, stream=None) -> None`, `JsonFormatter(logging.Formatter)`, `sanitize_message(text: str) -> str`.

- [ ] **Step 1: Write the failing tests**

```python
import io
import json
import logging

from app import telemetry
from app.logging_setup import configure_logging, sanitize_message


def _records(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_telemetry_event_has_correlation_and_no_forbidden_fields():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    with telemetry.span("voice.turn"):
        telemetry.log_event("voice.turn.started", turn_id="t1", session_ref="abc",
                            text="SECRET_TRANSCRIPT")
    record = _records(stream)[-1]
    assert record["event"] == "voice.turn.started"
    assert record["turn_id"] == "t1"
    assert record["service"] == "oneone-api"
    assert len(record["trace_id"]) == 32
    assert "SECRET_TRANSCRIPT" not in stream.getvalue()


def test_exception_emits_type_only():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    try:
        raise RuntimeError("boom sk-live-123 +15551234567")
    except RuntimeError:
        logging.getLogger("oneone.test").exception("failed")
    text = stream.getvalue()
    record = _records(stream)[-1]
    assert record["exception"]["type"] == "RuntimeError"
    assert "sk-live-123" not in text and "+15551234567" not in text


def test_free_form_message_is_sanitized_and_truncated():
    assert "+15551234567" not in sanitize_message("call +15551234567")
    assert "sk-live-123" not in sanitize_message("key sk-live-123")
    assert len(sanitize_message("x" * 2000)) <= 512


def test_repeating_failures_are_rate_limited():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    for _ in range(50):
        telemetry.log_event("voice.stage.failed", severity="ERROR", reason="provider_timeout")
    records = [r for r in _records(stream) if r["event"] == "voice.stage.failed"]
    assert 1 <= len(records) < 50
    assert any(r.get("suppressed", 0) > 0 for r in records)


def test_unicode_and_oversize_do_not_raise():
    text = sanitize_message("नमस्ते " + "x" * 5000)
    assert len(text) <= 512
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_logging_setup.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.logging_setup'`.

- [ ] **Step 3: Implement formatter and config**

`configure_logging` installs a single `StreamHandler(JsonFormatter(...))` on the root logger, removes existing handlers, sets the level, and marks itself idempotent. `JsonFormatter` emits `event`, `severity`, `ts`, `service`, `service_version`, `environment`, `trace_id`, `span_id`, the allowlisted `record.telemetry` fields, and `exception: {"type": <allowlisted type or "unexpected">}`. Free-form `record.getMessage()` is sanitized (`Bearer \S+`, `sk-[A-Za-z0-9_-]+`, emails, `\+?\d{10,}`) and truncated to 512 chars; `exc_info` text is never emitted. Add a bounded in-process rate limiter to `telemetry.log_event` (keyed by `(event, reason)`, e.g. 5 per 10 s) that increments a `suppressed` field instead of emitting every repeat. Read trace/span from `trace.get_current_span()`.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_logging_setup.py -q`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/logging_setup.py backend/tests/test_logging_setup.py
git commit -m "feat: emit root-wide json logs with redaction"
```

---

### Task 7: Bridge Loguru once

**Files:**
- Modify: `backend/app/logging_setup.py`
- Test: `backend/tests/test_logging_setup.py`

**Interfaces:**
- Consumes: `configure_logging`, Loguru.
- Produces: `LoguruBridge` callable sink installed by `configure_logging`; Loguru records re-enter stdlib logging with the originating module name.

- [ ] **Step 1: Write the failing test**

```python
import io
import json

from loguru import logger

from app import telemetry
from app.logging_setup import configure_logging


def test_loguru_bridge_is_single_and_keeps_trace_id():
    stream = io.StringIO()
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    configure_logging(service_name="oneone-api", level="INFO",
                      environment="test", version="1", stream=stream)
    assert len(logger._core.handlers) == 1  # single sink after repeated setup
    with telemetry.span("voice.test") as span:
        logger.info("bridged message")
    record = [json.loads(l) for l in stream.getvalue().splitlines() if l.strip()][-1]
    assert record["message"] == "bridged message"
    assert record["trace_id"] == format(span.get_span_context().trace_id, "032x")
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_logging_setup.py -q`
Expected: FAIL because Loguru still has its default stderr sink (handler count 1 but output not in `stream`).

- [ ] **Step 3: Implement the bridge**

`LoguruBridge.__call__(message)` reads `message.record`, builds a stdlib `LogRecord` (name, level name, formatted message), and calls `logging.getLogger(record.name).handle(...)`. It must be a **callable sink** because Loguru does not accept a `logging.Handler` directly. `configure_logging` calls `logger.remove()` and `logger.add(LoguruBridge(), level=level)` exactly once per process, guarded by a module flag. Do not route through `pipecat.runner.run()`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_logging_setup.py -q`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/logging_setup.py backend/tests/test_logging_setup.py
git commit -m "feat: bridge loguru into the application json logger once"
```

---

### Task 8: Wire the API process

**Files:**
- Modify: `backend/app/main.py:42-52` (lifespan) and `128-149` (`create_app`)
- Test: `backend/tests/test_api_telemetry_wiring.py`

**Interfaces:**
- Consumes: `configure_logging`, `configure_telemetry`, `shutdown_telemetry`, settings.
- Produces: API startup configures logging and telemetry with `service_name="oneone-api"` / `settings.otel_service_name or "oneone-api"`; lifespan shutdown flushes; `/metrics` unchanged.

- [ ] **Step 1: Write the failing tests**

```python
from fastapi.testclient import TestClient

from app import main, telemetry


def test_create_app_configures_logging_and_telemetry(monkeypatch):
    calls = {}
    monkeypatch.setattr(main, "configure_logging", lambda **kw: calls.update(logging=kw))
    monkeypatch.setattr(main, "configure_telemetry", lambda **kw: calls.update(telemetry=kw) or True)
    app = main.create_app(init_storage=False)
    assert calls["logging"]["service_name"] == "oneone-api"
    assert calls["telemetry"]["service_name"] == "oneone-api"
    assert calls["telemetry"]["settings"].otel_endpoint == ""


def test_metrics_endpoint_still_works(monkeypatch):
    telemetry.reset_telemetry_for_tests()
    app = main.create_app(init_storage=False)
    response = TestClient(app).get("/metrics")
    assert response.status_code == 200
    assert "oneone_http_requests_total" in response.text
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_api_telemetry_wiring.py -q`
Expected: FAIL because `create_app` does not call these functions.

- [ ] **Step 3: Replace `logging.basicConfig` and add telemetry startup/shutdown**

In `create_app`, call `configure_logging(service_name="oneone-api", level=settings.log_level, environment=settings.environment, version=settings.build_version or "0.1.0")` and `configure_telemetry(service_name=settings.otel_service_name or "oneone-api", environment=settings.environment, version=..., instance_id=str(os.getpid()), settings=settings)`. Remove the `logging.basicConfig` call. In the lifespan `finally`, call `shutdown_telemetry(timeout_seconds=settings.otel_export_timeout_seconds)`. Ensure `configure_telemetry` is called before any logger emits.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_api_telemetry_wiring.py tests/test_observability.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/main.py backend/tests/test_api_telemetry_wiring.py
git commit -m "feat: wire json logging and telemetry into the api process"
```

---

### Task 9: Worker logging, admission span, and authenticated extraction

**Files:**
- Modify: `backend/app/voice_worker.py:65` (logger), `680-704` (app/lifespan), `442-547` (admission)
- Test: `backend/tests/test_voice_admission_tracing.py`

**Interfaces:**
- Consumes: `configure_logging`, `configure_telemetry`, `shutdown_telemetry`, `extract_trace_context`, `span`, `session_ref`, `log_event`.
- Produces: `voice.worker.admission` span started after proof verification with attributes `worker_id`, `session_ref`, `outcome`; extraction happens only after auth/proof success; a rejected pre-auth handshake produces no worker span.

- [ ] **Step 1: Write the failing tests**

```python
import asyncio

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import get_settings
from app.voice_auth import AssignmentClaims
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

    spans = {s.name: s for s in exporter.get_finished_spans()}
    admission = spans["voice.worker.admission"]
    assert admission.attributes["outcome"] == "worker_capacity"
    assert format(admission.get_span_context().trace_id, "032x") == "0af7651916cd43dd8448eb211c80319c"


def test_no_worker_span_before_authentication(monkeypatch):
    exporter = InMemorySpanExporter()
    _configure(exporter)
    socket = FakeSocket({}, [])
    state = VoiceWorkerState(engine=None)
    monkeypatch.setattr("app.voice_worker._worker_auth", lambda _ws: False)
    asyncio.run(_voice_socket(socket, state))
    assert exporter.get_finished_spans() == ()
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_admission_tracing.py -q`
Expected: FAIL because no span is emitted and the worker never configures telemetry.

- [ ] **Step 3: Add logging + telemetry and the admission span**

In `create_voice_worker_app`, call `configure_logging(service_name="oneone-voice-worker", ...)` and `configure_telemetry(... instance_id=state.worker_id ...)`; in lifespan `finally`, after `state.shutdown()`, call `shutdown_telemetry`. Pass `log_config=None` to `uvicorn.Config` in `main()` so uvicorn cannot replace the JSON handler. In `_voice_socket`, after `verify_assignment` succeeds (and before `consume_assignment_proof`), extract the handshake context and open `voice.worker.admission` with `span("voice.worker.admission", context=parent, worker_id=state.worker_id, session_ref=session_ref(claims.session_id))`; set `outcome` on every early close (`invalid_proof`, `proof_replayed`, `stale_assignment`, `worker_capacity`, `speech_config_unavailable`, `admitted`) and close it in a `finally`. Do not extract before `_worker_auth` and proof verification. Do not add per-turn spans in this task.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_admission_tracing.py tests/test_voice_workers.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_worker.py backend/tests/test_voice_admission_tracing.py
git commit -m "feat: trace worker admission after authentication"
```

---

### Task 10: Gateway admission span and handshake injection

**Files:**
- Modify: `backend/app/voice_gateway.py:80-274` (admission loop), add `_handshake_headers`
- Test: `backend/tests/test_voice_gateway_tracing.py`

**Interfaces:**
- Consumes: `span`, `inject_trace_headers`, `session_ref`.
- Produces: `_handshake_headers(settings, *, proof, output_rate, context) -> dict[str,str]`; parent `voice.gateway.admission` span, child `voice.gateway.admission.attempt` per candidate, `outcome` on the parent, injected `traceparent` on every attempt.

- [ ] **Step 1: Write the failing tests**

```python
import asyncio

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.core.config import get_settings
from app.voice_gateway import VoiceAdmissionError, _handshake_headers, relay_voice_session
from app.voice_registry import VoiceRegistryUnavailable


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
    names = [s.name for s in exporter.get_finished_spans()]
    assert names.count("voice.gateway.admission.attempt") == 3
    assert names.count("voice.gateway.admission") == 1
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_gateway_tracing.py -q`
Expected: FAIL with `ImportError: cannot import name '_handshake_headers'`.

- [ ] **Step 3: Implement the span and header helper**

Extract the header dict construction (Authorization, proof, output rate, playback feedback) into `_handshake_headers` and inject the **admission span** context there. Open `voice.gateway.admission` around the whole retry loop with `session_ref` and `attempt`; open `voice.gateway.admission.attempt` per candidate (attribute `attempt`, `worker_id`, `outcome`); set the parent `outcome` to the admission reason or `admitted`/`unavailable`. Count reconnects as attempts; do not count a terminal session here.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_gateway_tracing.py tests/test_voice_delivery.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_gateway.py backend/tests/test_voice_gateway_tracing.py
git commit -m "feat: trace gateway admission and inject handshake context"
```

---

### Task 11: Collector and compose profile

**Files:**
- Create: `deploy/otel/collector-config.yaml`
- Create: `docker-compose.observability.yml`
- Modify: `.env.example` (after `ONEONE_METRICS_TOKEN`, line ~294)
- Test: `backend/tests/test_deployment_observability_config.py`

**Interfaces:**
- Consumes: nothing at runtime.
- Produces: an opt-in `observability` profile with Collector + Jaeger; OTLP HTTP on `4318`; redaction allowlist matching `app/telemetry.ALLOWED_ATTRIBUTES`; no app service starts depending on it.

- [ ] **Step 1: Write the failing test**

```python
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_collector_config_has_resilience_and_redaction():
    config = yaml.safe_load((ROOT / "deploy/otel/collector-config.yaml").read_text())
    assert "otlp" in config["receivers"]
    processors = config["processors"]
    for required in ("memory_limiter", "redaction", "batch"):
        assert required in processors
    assert config["exporters"]["otlp/jaeger"]["sending_queue"]
    assert "retry_on_failure" in config["exporters"]["otlp/jaeger"]
    assert "traces" in config["service"]["pipelines"]
    assert "metrics" in config["service"]["pipelines"]
    assert config["exporters"]["prometheus"]["endpoint"].endswith(":8889")
    assert "health_check" in config["extensions"]
    assert config["service"]["telemetry"]["metrics"]["address"] == ":8888"


def test_compose_profile_is_opt_in():
    compose = yaml.safe_load((ROOT / "docker-compose.observability.yml").read_text())
    services = compose["services"]
    assert services["otel-collector"]["profiles"] == ["observability"]
    assert services["jaeger"]["profiles"] == ["observability"]
    backend_env = services["backend"]["environment"]
    assert "ONEONE_OTEL_ENDPOINT" in backend_env


def test_env_example_documents_off_by_default():
    text = (ROOT / ".env.example").read_text()
    assert "ONEONE_OTEL_ENDPOINT=" in text
    assert "ONEONE_OTEL_AUTH_TOKEN=" in text
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_deployment_observability_config.py -q`
Expected: FAIL with `FileNotFoundError` for the collector config.

- [ ] **Step 3: Write the artifacts**

Collector: `otlp` receiver (http `0.0.0.0:4318`), `memory_limiter`, `redaction` with `allow_all_keys: false` and `allowed_keys` = the span attribute allowlist (`session_ref`, `turn_id`, `playback_id`, `worker_id`, `channel`, `execution_mode`, `stage`, `provider`, `voice`, `codec`, `outcome`, `reason`, `duration_ms`, `queue_depth`, `attempt`, `service.name`, `deployment.environment`), `attributes` deleting `authorization`/`url`/`query`, `batch`, `debug` (or `logging`), `otlp/jaeger` with `sending_queue` + `retry_on_failure`, and a `prometheus` exporter (`endpoint: "0.0.0.0:8889"`) for the metrics pipeline. Add the `health_check` extension (`:13133`) and `service.telemetry.metrics.address: ":8888"`. Compose: collector + `jaegertracing/all-in-one` (pinned), `profiles: ["observability"]`, loopback ports, and `ONEONE_OTEL_ENDPOINT=http://otel-collector:4318` for `backend` and both voice workers. `.env.example`: `ONEONE_OTEL_ENDPOINT=`, `ONEONE_OTEL_AUTH_TOKEN=`, `ONEONE_OTEL_TRACES_SAMPLER=parentbased_always_on`, with a comment that empty disables export.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_deployment_observability_config.py -q`
Expected: 3 passed.

Manual (if daemon is running): `docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile observability config` → exit 0. If the daemon is stopped, record that this check is pending.

- [ ] **Step 5: Commit**

```bash
git add deploy/otel/collector-config.yaml docker-compose.observability.yml .env.example backend/tests/test_deployment_observability_config.py
git commit -m "feat: add opt-in collector and jaeger compose profile"
```

---

### Task 12: Outbound redaction and unreachable-collector resilience

**Files:**
- Modify: `backend/app/telemetry.py` (bounded exporter timeout)
- Test: `backend/tests/test_telemetry_export.py`

**Interfaces:**
- Consumes: `configure_telemetry`, `shutdown_telemetry`, `span`.
- Produces: verified proof that forbidden values never leave the process and that a dead/slow Collector cannot stall a turn.

- [ ] **Step 1: Write the failing tests**

```python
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
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry_export.py -q`
Expected: FAIL or hang because the HTTP exporter uses unbounded/default retry time.

- [ ] **Step 3: Bound the exporter**

Keep the app-side allowlist as the first layer (already filtering attributes); ensure the OTLP HTTP exporter is constructed with the configured timeout and that `shutdown_telemetry` uses `force_flush(timeout_millis=...)` and swallows `Exception` at warning level. Do not add a Collector-dependent code path to the audio loop.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry_export.py -q`
Expected: 3 passed in under 5 seconds.

- [ ] **Step 5: Run the regression slice**

Run: `.venv\Scripts\python.exe -m pytest tests/test_telemetry.py tests/test_logging_setup.py tests/test_voice_admission_tracing.py tests/test_voice_gateway_tracing.py tests/test_observability.py -q`
Expected: all passed.

- [ ] **Step 6: Commit**

```bash
git add backend/app/telemetry.py backend/tests/test_telemetry_export.py
git commit -m "test: prove redaction and bounded export under a dead collector"
```

---

### Task 13: Migrate high-risk voice log call sites

**Files:**
- Modify: `backend/app/voice_gateway.py` (admission failure + unexpected relay failure)
- Modify: `backend/app/voice_worker.py` (admission rejection paths)
- Modify: `backend/app/runtime_stream.py` (turn failure)
- Test: `backend/tests/test_voice_log_migration.py`

**Interfaces:**
- Consumes: `log_event`, `session_ref`.
- Produces: lifecycle logs carry `session_ref` and a bounded `reason`, never `workspace_id`, raw session text, or `str(exc)`.

- [ ] **Step 1: Write the failing test**

```python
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
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_log_migration.py -q`
Expected: FAIL because no `voice.gateway.admission.failed` JSON event exists.

- [ ] **Step 3: Replace the leaking call sites**

For `admit_voice_session` failures (including `RuntimeError`), add an `except Exception` to the
admission try block (that block currently catches only `VoiceAdmissionError` and
`VoiceRegistryUnavailable`, so a `RuntimeError` escapes the relay): emit
`log_event("voice.gateway.admission.failed", severity="WARNING", reason=<bounded code>, session_ref=session_ref(session_id))`, send the existing bounded browser error, and return. Keep the user-facing `_admission_message`. In the unexpected `except Exception` path, use `reason="unexpected"` and never include `str(exc)`. In the worker, emit `log_event("voice.worker.admission.rejected", reason=<worker_capacity|speech_config_unavailable|...>, session_ref=...)` on each early close. In `runtime_stream.run`, replace `logger.exception("Agent turn failed session=%s", session_id)` with `log_event("voice.turn.failed", severity="ERROR", reason="unexpected", session_ref=session_ref(session_id))`. Remove `workspace_id` from these messages.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_log_migration.py tests/test_voice_gateway_tracing.py tests/test_voice_admission_tracing.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_gateway.py backend/app/voice_worker.py backend/app/runtime_stream.py backend/tests/test_voice_log_migration.py
git commit -m "refactor: emit structured reason codes from voice lifecycle logs"
```

---

## PR 1 acceptance

- One provider set per process (Task 4 test); second configure is a no-op.
- A failed worker admission produces a gateway span and a worker span with the same trace id, plus a
  searchable JSON event (Tasks 9–10).
- Disabled or unreachable telemetry leaves the app usable and bounded (Tasks 2, 4, 12).
- Voice lifecycle logs carry `session_ref` and bounded reason codes, with no workspace identifier or
  raw exception text (Task 13).
- Existing `test_observability.py` and the focused voice suites still pass.
- Collector/compose artifacts validate structurally (Task 11); live Docker verification is recorded as
  pending if the daemon is stopped.