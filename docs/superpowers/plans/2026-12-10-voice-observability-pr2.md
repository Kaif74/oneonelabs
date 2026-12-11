# Voice Observability PR 2 — Server stage instrumentation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Instrument the server voice path so every transport (local browser, worker preview, carrier) emits the same stage spans, one histogram per measured duration in seconds, and one terminal outcome per turn — with fault-injection tests that prove each stage is independently observable, that a cancelled reply is never counted as complete, and that spans always close.

**Architecture:** `backend/app/voice_metrics.py` is a thin instrument registry over PR 1's `telemetry.get_meter()`: it owns the seconds bucket contract, the low-cardinality metric-label allowlist, and cached histogram/counter instruments. The Deepgram transport (`deepgram_audio.py`) is the single shared stage implementation; it opens a per-turn root `voice.turn` trace with a span **link** to the worker admission context, records exactly one outcome in `finally`, and records stage histograms from timestamps the code already keeps (plus one new `tts_request_at`). `voice_pipeline.py` adds one manual `voice.pipecat.bridge` span. The gateway/worker/carrier adapters pass `channel`/`execution_mode` and the admission link so all three transports produce comparable stage names. PR 1's three INFO logs, the `voice_turns.py` queue wait, and the runtime `took_ms` are reused as the measurement sources, never re-timed.

**Tech Stack:** Python 3.11+, FastAPI, OpenTelemetry SDK 1.45.1 (`get_meter`, `InMemoryMetricReader` for tests), pytest, Pipecat 1.14.0 (present in the dev venv via the `audio` extra), asyncio.

**Spec:** `docs/superpowers/specs/2026-12-09-voice-observability-design.md`
**Program index:** `docs/superpowers/plans/2026-12-09-voice-observability-program.md`
**Format exemplar:** `docs/superpowers/plans/2026-12-09-voice-observability-pr1.md`

## PR 1 interfaces this plan consumes (do not rename)

From `backend/app/telemetry.py` (frozen in PR 1, already present on this branch):

```python
def span(name: str, *, context: Context | None = None,
         links: Sequence[Link] | None = None, **attributes: object) -> ContextManager[Span]: ...
def get_meter(name: str = "oneone") -> Meter: ...
def session_ref(session_id: str) -> str: ...
def log_event(event: str, *, severity: str = "INFO", **fields: object) -> None: ...
def allowed_attributes(**fields: object) -> dict[str, object]: ...
```

PR 2 also reads (does not change) `telemetry.reset_telemetry_for_tests`, `telemetry.configure_telemetry`, and the `span_exporter`/`metric_reader` test seams. PR 2 must not rename or reimplement any of these.

## Global Constraints (pinned from the spec)

- **Seconds only.** Every histogram measures a duration in **seconds** (`unit="s"`). No milliseconds enter a metric instrument; only existing log fields stay in ms.
- **Fixed buckets**, exactly: `0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0`. The **1.2 s** bucket is the release-gate reference and must be present in every duration histogram.
- **Monotonic clocks only.** All durations are `time.monotonic()`/`time.perf_counter()` deltas inside one process. **No cross-machine or cross-clock subtraction.** Provider timestamps (`_nova_result_end`, `UtteranceEnd.last_word_end`) are used only as *detection cues*; the recorded duration is a local monotonic delta between two local observations, documented as a labeled proxy.
- **Close in `finally`.** Every span opened in this PR closes in a `finally` (or an equivalent context manager), including on cancellation and timeout.
- **Low-cardinality labels only.** Metric labels are restricted to `channel ∈ {browser, worker_preview, carrier}`, `execution_mode ∈ {local, worker}`, finite `outcome`/`decision`/`status`/`reason`/`stage`/`provider`/`codec` values. `session_ref`, `turn_id`, `playback_id`, model names, and voice names are **never** metric labels.
- **Outcome-once, and never a completed cancellation.** A per-turn guard sets one terminal outcome among `completion | cancellation | timeout | failure`. `asyncio.CancelledError`, `TurnCancelled`, and `VoiceOwnershipLost` map to cancellation/ownership-loss and must never increment `voice.turn.completions`. A cancelled reply's `playback_id` is never reassigned to the next turn.
- **Reuse, do not duplicate.** The three existing `deepgram_audio.py` INFO logs, `voice_turns.py:102` queue wait, and `runtime.py:996` `took_ms` are the measurement sources. Each is converted to (log event + one histogram) or (histogram only) exactly once — no second timer, no second record.
- **No Pipecat native tracing.** Never call `pipecat.utils.tracing.setup_tracing` and never set `enable_tracing=True`. Only add a manual `voice.pipecat.bridge` span. Only the Pipecat bridge span is gated by Pipecat availability; `stream_deepgram` stage spans are unconditional (`deepgram_audio.py` does not import Pipecat).
- **Telemetry never makes a call worse.** With no provider installed, `get_meter()` returns a no-op meter and every call is safe. Metric recording must never raise into the audio path; wrap instrument lookup so an unexpected SDK error degrades to a no-op.
- **Windows/PowerShell.** Python test commands run from `backend` as `.venv\Scripts\python.exe -m pytest tests/<file> -q`. (PR 2 adds no Node tests; the browser/carrier Node suites are PR 3.)
- **Do not edit test files PR 2 does not own.** PR 1 test files (`test_telemetry.py`, `test_logging_setup.py`, `test_voice_admission_tracing.py`, `test_voice_gateway_tracing.py`, `test_voice_log_migration.py`, `test_telemetry_export.py`, `test_dependency_contract.py`) and unrelated suites are read-only here. New PR 2 tests go in new files. Shared provider doubles are **imported** from `test_voice_turn_state.py`, `test_voice_delivery.py`, and `test_carrier_media.py`, never edited.
- **Backward-compatible signatures.** New parameters on `stream_deepgram`, `_handshake_headers`, etc. must have defaults so existing PR 1 and transport tests keep passing unchanged.
- **Do not touch the existing uncommitted `provider_allow_any_host`/`runtime_stream.py` logger changes** beyond the edits named here.

## Review Focus

- **Cross-task timing correctness.** `voice.tts.first_pcm.duration`, `voice.media.first_send.duration`, and `voice.turn.provider_eos_to_first_audio.duration` are measured across `run_turn`/`receive_tts`/`receive_stt`. Each must be recorded exactly once per reply, from local monotonic timestamps stored on the reply, and must not double-count on a replayed provider final. (Tasks 7, 8)
- **Cancelled ≠ completed.** Interrupting a turn mid-reply must increment `voice.turn.cancellations` and never `voice.turn.completions`; the cancelled reply's `playback_id` must differ from the next turn's. (Tasks 5, 15)
- **Metric cardinality.** A hostile or noisy turn must not create unbounded label values; unknown labels are dropped by the allowlist, not passed through. (Task 1)
- **Worker channel detection.** The worker cannot see whether the gateway relayed a browser or a carrier socket; a bounded handshake header provides it. An older gateway that omits the header must degrade to `worker_preview`, never crash. (Tasks 12, 13)
- **Local divergence.** `stream_deepgram` is the shared path; the ffmpeg-whisper/flite `LocalAudioPipeline` is the only divergent path and must emit the same audio stage names (`voice.stt`/`voice.llm`/`voice.tts`) without importing Pipecat into the core image. The transport-owned `voice.media.send`/`voice.turn` spans do not apply to it. (Task 11)
- **Pipecat absent.** `voice_pipeline.py` imports Pipecat, so its span only exists where Pipecat is installed; nothing in `deepgram_audio.py` may depend on it. (Task 10)
- **Disabled telemetry.** Every new call site must be a no-op when no provider is installed and must not raise. (All tasks; asserted in Task 1.)

---

### Task 1: Voice metric instrument registry

**Files:**
- Create: `backend/app/voice_metrics.py`
- Create: `backend/tests/voice_metrics_fixture.py`
- Test: `backend/tests/test_voice_metrics.py`

**Interfaces:**
- Consumes: `telemetry.get_meter`, `telemetry.allowed_attributes`.
- Produces:
  - `SECONDS_BUCKETS: tuple[float, ...]`
  - `HISTOGRAM_NAMES: frozenset[str]`, `COUNTER_NAMES: frozenset[str]`, `METRIC_LABELS: frozenset[str]`
  - `reset_voice_metrics_for_tests() -> None`
  - `labels(**fields: str) -> dict[str, str]`
  - `record_duration(name: str, seconds: float, **labels: str) -> None`
  - `increment(name: str, amount: int = 1, **labels: str) -> None`
  - Test fixture: `enable_voice_telemetry(**settings_overrides) -> tuple[InMemorySpanExporter, InMemoryMetricReader]`, `histogram_sum(reader, name) -> float`, `histogram_count(reader, name) -> int`, `counter_value(reader, name, **labels) -> int`.

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/test_voice_metrics.py
import pytest

from app import telemetry, voice_metrics
from app.core.config import Settings
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum, counter_value


def test_histograms_are_seconds_with_the_1_2_bucket():
    assert isinstance(voice_metrics.SECONDS_BUCKETS, tuple)
    assert voice_metrics.SECONDS_BUCKETS[0] == 0.05
    assert 1.2 in voice_metrics.SECONDS_BUCKETS
    assert "voice.tts.first_pcm.duration" in voice_metrics.HISTOGRAM_NAMES


def test_record_and_read_a_histogram():
    _exporter, reader = enable_voice_telemetry()
    voice_metrics.record_duration("voice.tts.first_pcm.duration", 1.25)
    assert histogram_count(reader, "voice.tts.first_pcm.duration") == 1
    assert histogram_sum(reader, "voice.tts.first_pcm.duration") == pytest.approx(1.25)


def test_counter_labels_are_allowlisted_and_low_cardinality():
    _exporter, reader = enable_voice_telemetry()
    voice_metrics.increment("voice.provider.errors", provider="deepgram", stage="tts",
                            turn_id="t1", playback_id="p1")
    assert counter_value(reader, "voice.provider.errors", provider="deepgram", stage="tts") == 1
    # turn_id / playback_id are not metric labels and must never appear.
    data = reader.get_metrics_data()
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                for dp in metric.data.data_points:
                    assert "turn_id" not in (dp.attributes or {})
                    assert "playback_id" not in (dp.attributes or {})


def test_disabled_telemetry_is_a_noop():
    telemetry.reset_telemetry_for_tests()
    voice_metrics.reset_voice_metrics_for_tests()
    voice_metrics.record_duration("voice.tts.first_pcm.duration", 0.5)  # must not raise
    voice_metrics.increment("voice.turn.completions")
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_metrics.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.voice_metrics'`.

- [ ] **Step 3: Implement the registry and the test fixture**

`backend/app/voice_metrics.py`:

```python
SECONDS_BUCKETS: tuple[float, ...] = (0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0)

HISTOGRAM_NAMES: frozenset[str] = frozenset({
    "voice.stt.connect.duration", "voice.stt.endpoint.duration",
    "voice.stt.utterance_end.delay", "voice.turn.queue_wait.duration",
    "voice.llm.first_delta.duration", "voice.llm.complete.duration",
    "voice.tts.first_pcm.duration", "voice.media.first_send.duration",
    "voice.turn.provider_eos_to_first_audio.duration", "voice.turn.start_to_first_audio",
    "voice.pipecat.bridge.duration", "voice.carrier.mark.duration",
})

COUNTER_NAMES: frozenset[str] = frozenset({
    "voice.turn.attempts", "voice.turn.completions", "voice.turn.cancellations",
    "voice.turn.timeouts", "voice.turn.failures", "voice.worker.admissions",
    "voice.ownership.losses", "voice.relay.reconnects", "voice.echo.suppressed",
    "voice.interruptions", "voice.stale_audio.discarded", "voice.carrier.marks",
    "voice.provider.errors",
})

METRIC_LABELS: frozenset[str] = frozenset({
    "channel", "execution_mode", "outcome", "decision", "status", "reason",
    "stage", "provider", "codec",
})

def reset_voice_metrics_for_tests() -> None: ...
def labels(**fields: str) -> dict[str, str]: ...          # keep METRIC_LABELS, str() values
def record_duration(name: str, seconds: float, **labels: str) -> None: ...
def increment(name: str, amount: int = 1, **labels: str) -> None: ...
```

Cache each instrument on first use keyed by the current meter object returned by `telemetry.get_meter()`; clear the cache in `reset_voice_metrics_for_tests()`. Guard instrument creation so an SDK error degrades to a no-op (never raise into the audio path). `name` outside the frozen sets is a programming error: drop it (do not raise in production).

`backend/tests/voice_metrics_fixture.py` builds an `InMemorySpanExporter` + `InMemoryMetricReader`, calls `telemetry.reset_telemetry_for_tests()` then `telemetry.configure_telemetry(..., span_exporter=..., metric_reader=...)` with `Settings(_env_file=None, **overrides)`, then `voice_metrics.reset_voice_metrics_for_tests()`. `histogram_*`/`counter_value` walk `reader.get_metrics_data()`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_metrics.py -q`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_metrics.py backend/tests/voice_metrics_fixture.py backend/tests/test_voice_metrics.py
git commit -m "feat: add voice metric instrument registry with seconds buckets"
```

---

### Task 2: Reuse the turn queue wait as a histogram

**Files:**
- Modify: `backend/app/voice_turns.py` (`VoiceTurnQueue.get`, after line 102)
- Test: `backend/tests/test_voice_queue_wait_metric.py`

**Interfaces:**
- Consumes: `voice_metrics.record_duration`.
- Produces: `voice.turn.queue_wait.duration` recorded once per `VoiceTurnQueue.get()` from the existing `self.last_wait_seconds` (no new timer).

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_queue_wait_metric.py
import asyncio

from app.voice_turns import VoiceTurnQueue
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum


def test_queue_wait_is_recorded_once_from_the_existing_measurement():
    _exporter, reader = enable_voice_telemetry()
    queue = VoiceTurnQueue()

    async def run():
        queue.admit("hello")
        await asyncio.sleep(0.02)
        assert await queue.get() == "hello"

    asyncio.run(run())
    assert histogram_count(reader, "voice.turn.queue_wait.duration") == 1
    assert histogram_sum(reader, "voice.turn.queue_wait.duration") >= 0.01
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_queue_wait_metric.py -q`
Expected: FAIL with `histogram_count(...) == 0` (no instrument is recorded).

- [ ] **Step 3: Record the histogram in `get()`**

In `VoiceTurnQueue.get`, immediately after `self.last_wait_seconds = max(0.0, time.monotonic() - admitted_at)` (line ~102), call `voice_metrics.record_duration("voice.turn.queue_wait.duration", self.last_wait_seconds)`. Do not add a second timestamp and do not add labels (the queue is provider- and channel-agnostic).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_queue_wait_metric.py tests/test_voice_turns.py -q`
Expected: all passed (existing `test_queue_age_is_recorded_at_dispatch` still passes).

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_turns.py backend/tests/test_voice_queue_wait_metric.py
git commit -m "feat: record turn queue wait histogram from the existing measurement"
```

---

### Task 3: Count the live barge-in and echo decisions

**Files:**
- Modify: `backend/app/voice_barge_in.py` (add bounded decision vocabulary)
- Modify: `backend/app/deepgram_audio.py` (`interrupt`, `transcript_is_echo` call sites)
- Test: `backend/tests/test_voice_interruption_metrics.py`

**Interfaces:**
- Consumes: `voice_metrics.increment`.
- Produces: `INTERRUPTION_DECISIONS: frozenset[str]` and `interruption_decision_label(source: str) -> str` in `voice_barge_in.py`; `voice.interruptions{decision}` and `voice.echo.suppressed{reason}` counted from the decisions `deepgram_audio` actually makes. `CallerSpeechPolicy` is **not** wired into the live path and is not instrumented.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_interruption_metrics.py
from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, counter_value

import asyncio


def test_manual_stop_counts_an_explicit_request_interruption(monkeypatch):
    enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            io.send_control({"type": "interrupt", "request_id": "stop-1"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")

    asyncio.run(run())


def test_echo_final_counts_a_suppression_not_an_interruption(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            io.send_control({"type": "playback.progress", "playback_id": started["playback_id"],
                             "state": "playing", "played_samples": len(io.audio) // 2})
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt({"type": "Results", "is_final": True, "speech_final": True,
                           "channel": {"alternatives": [{"transcript": "in the evening"}]}})
            await asyncio.sleep(0.25)
            assert counter_value(reader, "voice.echo.suppressed", reason="reply_echo") == 1

    asyncio.run(run())
```

The fixture for the first test only needs the counter to be observable through `reader`; prefer the `enable_voice_telemetry()` return value in both tests and assert `voice.interruptions{decision="explicit_request"} >= 1` and `voice.interruptions{decision="caller_final"}` for the echo test is absent.

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_interruption_metrics.py -q`
Expected: FAIL — `counter_value(...) == 0` because no interruption/echo counters exist.

- [ ] **Step 3: Add the vocabulary and the call sites**

`voice_barge_in.py`:

```python
INTERRUPTION_DECISIONS: frozenset[str] = frozenset(
    {"explicit_request", "caller_interim", "caller_final", "user_message", "ownership_loss"}
)

def interruption_decision_label(source: str) -> str:
    """Map an internal interrupt source to a bounded decision label."""
```

Return `"explicit_request"` for the unknown/`None` fallback so labels stay finite.

`deepgram_audio.py`: at each `interrupt()` invocation record `voice_metrics.increment("voice.interruptions", decision=interruption_decision_label(source))` for the source (`explicit_request` for the `interrupt` control frame request, `caller_interim`/`caller_final` for the STT paths, `user_message` for typed control). Where `transcript_is_echo(...)` returns true, call `voice_metrics.increment("voice.echo.suppressed", reason="reply_echo")`. Record once per decision; do not record on the non-firing branch of `interrupt()` (the function returns `False` without stopping anything).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_interruption_metrics.py tests/test_voice_turn_state.py tests/test_voice_barge_in_policy.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_barge_in.py backend/app/deepgram_audio.py backend/tests/test_voice_interruption_metrics.py
git commit -m "feat: count live barge-in and echo-suppression decisions"
```

---

### Task 4: STT connect stage span and duration

**Files:**
- Modify: `backend/app/deepgram_audio.py` (`stream_deepgram` socket setup, lines ~546–588)
- Test: `backend/tests/test_voice_stt_connect_metric.py`

**Interfaces:**
- Consumes: `telemetry.span`, `voice_metrics.record_duration`.
- Produces: a `voice.stt` span around the provider socket setup and `voice.stt.connect.duration` recorded once per session from a local monotonic delta taken immediately before the `asyncio.TaskGroup` open to just after `recognition` is ready.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_stt_connect_metric.py
import asyncio

from test_voice_turn_state import voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count


def test_stt_connect_duration_is_recorded_and_the_span_closes(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3"):
            pass

    asyncio.run(run())
    assert histogram_count(reader, "voice.stt.connect.duration") == 1
    names = [s.name for s in exporter.get_finished_spans()]
    assert names.count("voice.stt") == 1
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_stt_connect_metric.py -q`
Expected: FAIL — histogram count is 0 and no `voice.stt` span is exported.

- [ ] **Step 3: Instrument the setup block**

Capture `connect_started = time.monotonic()` immediately before `async with asyncio.TaskGroup() as setup:`; after `stt, tts, payload = ...` record `voice_metrics.record_duration("voice.stt.connect.duration", time.monotonic() - connect_started)` and, around the same region, open `with telemetry.span("voice.stt", session_ref=..., channel=channel, execution_mode=execution_mode):` so the span closes when setup completes. Because STT and TTS sockets open in parallel, the recorded value is the combined-open proxy; add a one-line comment that it is an STT-first proxy (the spec lists it under `stream_deepgram` open).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_stt_connect_metric.py tests/test_voice_turn_state.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/deepgram_audio.py backend/tests/test_voice_stt_connect_metric.py
git commit -m "feat: record stt connect stage span and duration"
```

---

### Task 5: Per-turn root trace, admission link, and outcome-once

**Files:**
- Modify: `backend/app/deepgram_audio.py` (`stream_deepgram` signature; `run_turn`; `dispatch`)
- Test: `backend/tests/test_voice_turn_outcome.py`

**Interfaces:**
- Consumes: `telemetry.span`, `telemetry.session_ref`, `telemetry.log_event`, `voice_metrics.increment`.
- Produces:
  - `stream_deepgram(..., channel: str = "browser", execution_mode: str = "local", admission_links: Sequence[Link] | None = None) -> VoiceClose`
  - A per-turn root `voice.turn` span (`context=Context()`, `links=admission_links`) with attributes `session_ref`, `turn_id`, `channel`, `execution_mode`.
  - Exactly one of `voice.turn.attempts`/`completions`/`cancellations`/`timeouts`/`failures`, and one `voice.turn.completed|cancelled|timeout|failed` event, per turn.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_turn_outcome.py
import asyncio

from opentelemetry.trace import Link
from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, counter_value


def test_completed_turn_records_exactly_one_completion(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert counter_value(reader, "voice.turn.completions") == 1
    assert counter_value(reader, "voice.turn.cancellations") == 0


def test_cancelled_turn_is_never_counted_as_completed(monkeypatch):
    exporter, reader = enable_voice_telemetry()
    parent = __import__("app.telemetry", fromlist=["telemetry"]).extract_trace_context(
        {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}
    )
    from opentelemetry import trace
    link = Link(trace.get_current_span(parent).get_span_context())

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3",
                                 admission_links=[link]) as (fake, io):
            await _start_turn(io)
            started = await _finished_reply(io, 0)
            io.send_control({"type": "interrupt", "request_id": "stop-1"})
            await io.wait_until(lambda: io.typed("audio.interrupted"), label="interrupt")

    asyncio.run(run())
    assert counter_value(reader, "voice.turn.cancellations") == 1
    assert counter_value(reader, "voice.turn.completions") == 0
    turns = [s for s in exporter.get_finished_spans() if s.name == "voice.turn"]
    assert turns and turns[0].parent is None
    assert turns[0].links
    assert turns[0].links[0].context.trace_id == 0x0AF7651916CD43DD8448EB211C80319C
```

`voice_session` in `test_voice_turn_state.py` calls `stream_deepgram(io, None, "ses_test", "ws_demo", config, turn_runner=runner)`. To pass `admission_links` from the fixture without editing that file, pass it through the existing `turn_runner`? Prefer: extend the **new** test to call `stream_deepgram` directly with `admission_links=` (copying the `voice_session` setup), or monkeypatch `app.deepgram_audio.stream_deepgram` with `functools.partial(stream_deepgram, admission_links=[link])` as the latency fixture already does. Use the `partial` approach; do not edit `test_voice_turn_state.py`.

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_turn_outcome.py -q`
Expected: FAIL — `counter_value(...) == 0` and `TypeError: stream_deepgram() got an unexpected keyword argument 'admission_links'`.

- [ ] **Step 3: Add the per-turn root span and outcome guard**

Add the three keyword parameters (defaults above) to `stream_deepgram`; compute `session_ref_value = session_ref(session_id)` once. In `run_turn`, wrap the existing body:

```python
from opentelemetry.context import Context

with telemetry.span("voice.turn", context=Context(), links=admission_links,
                    session_ref=session_ref_value, turn_id=turn_id,
                    channel=channel, execution_mode=execution_mode) as turn_span:
    voice_metrics.increment("voice.turn.attempts")
    outcome = None
    try:
        ...  # existing run_turn body
        outcome = "completion"
    except (asyncio.CancelledError, TurnCancelled):
        outcome = "cancellation"
        raise
    except TimeoutError:
        outcome = "timeout"
        raise
    except VoiceOwnershipLost:
        outcome = "cancellation"
        raise
    except Exception:
        outcome = "failure"
        raise
    finally:
        outcome = outcome or "failure"
        turn_span.set_attribute("outcome", outcome)
        voice_metrics.increment(f"voice.turn.{_OUTCOME_COUNTER[outcome]}")
        telemetry.log_event(f"voice.turn.{_OUTCOME_EVENT[outcome]}",
                            turn_id=turn_id, session_ref=session_ref_value,
                            channel=channel, execution_mode=execution_mode)
```

`_OUTCOME_COUNTER = {"completion": "completions", "cancellation": "cancellations", "timeout": "timeouts", "failure": "failures"}`. The `finally` sets the outcome exactly once; a cancellation therefore records `cancellations` and never `completions`. Do not move `playback_id`; `begin_reply` already scopes it per turn. Import `VoiceOwnershipLost` from `app.voice_ownership`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_turn_outcome.py tests/test_voice_turn_state.py -q`
Expected: all passed (existing turn-state behavior unchanged).

- [ ] **Step 5: Commit**

```bash
git add backend/app/deepgram_audio.py backend/tests/test_voice_turn_outcome.py
git commit -m "feat: add per-turn root trace with admission link and outcome-once"
```

---

### Task 6: LLM stage span and re-timed histograms from existing timestamps

**Files:**
- Modify: `backend/app/deepgram_audio.py` (`run_turn` event loop, lines ~1026–1108)
- Test: `backend/tests/test_voice_llm_metrics.py`

**Interfaces:**
- Consumes: `telemetry.span`, `telemetry.log_event`, `voice_metrics.record_duration`.
- Produces: a `voice.llm` child span of `voice.turn` around the model event loop; `voice.llm.first_delta.duration` from the existing `first_delta_at - started_at`; `voice.llm.complete.duration` from the `assistant.completed` event's reused `took_ms` (seconds). The existing `voice turn first delta ms` / `voice turn llm complete ms` records become structured events `voice.llm.first_delta` / `voice.llm.complete` (one record each, no duplication).

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_llm_metrics.py
import asyncio

from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum


def test_llm_stage_records_first_delta_and_complete(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def slow_runner(_engine, _session_id, _workspace_id, text, **_options):
        await asyncio.sleep(0.05)
        yield {"type": "assistant.delta", "text": "The pool closes at ten."}
        yield {
            "type": "assistant.completed", "took_ms": 700,
            "message": {"id": "m", "role": "agent", "text": "The pool closes at ten.",
                        "time": "", "tool_name": None, "tool_status": None, "latency_ms": None},
            "citations": [], "tool_calls": [], "guardrails": [],
            "provider": "openai-compatible", "provider_error": None,
            "session_status": "active", "workflow_state": {},
        }

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3", turn_runner=slow_runner) as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_count(reader, "voice.llm.first_delta.duration") == 1
    assert histogram_sum(reader, "voice.llm.first_delta.duration") >= 0.04
    assert histogram_sum(reader, "voice.llm.complete.duration") == 0.7  # reused took_ms
    assert any(s.name == "voice.llm" for s in exporter.get_finished_spans())
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_llm_metrics.py -q`
Expected: FAIL — no `voice.llm.*` histogram and no `voice.llm` span.

- [ ] **Step 3: Instrument the event loop**

Open `with telemetry.span("voice.llm", session_ref=..., turn_id=turn_id):` around the `async with aclosing(run_events(...))` block. Where `first_delta_at` is set (line ~1082), replace the `logger.info("voice turn first delta ms=...")` with `telemetry.log_event("voice.llm.first_delta", duration_ms=round((first_delta_at - started_at) * 1000))` and `voice_metrics.record_duration("voice.llm.first_delta.duration", first_delta_at - started_at)`. Where `assistant.completed` is handled (line ~1099), replace the `logger.info("voice turn llm complete ms=...")` with `telemetry.log_event("voice.llm.complete", duration_ms=...)` and record `voice.llm.complete.duration` from `event.get("took_ms", 0) / 1000.0` (reuse the runtime measurement; fall back to the `started_at` delta only if `took_ms` is absent). One record per timestamp.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_llm_metrics.py tests/test_voice_turn_state.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/deepgram_audio.py backend/tests/test_voice_llm_metrics.py
git commit -m "feat: record llm stage span and reuse llm timing logs"
```

---

### Task 7: TTS first-PCM boundary, media send, and the relabeled turn-start log

**Files:**
- Modify: `backend/app/deepgram_audio.py` (`_ReplyState`, `begin_reply`, `speak`, `receive_tts`, `send_audio`)
- Test: `backend/tests/test_voice_tts_metrics.py`

**Interfaces:**
- Consumes: `telemetry.span`, `telemetry.log_event`, `voice_metrics.record_duration`.
- Produces: `_ReplyState.tts_request_at`, `.first_pcm_at`, `.first_pcm_recorded`, `.first_send_at`; `voice.tts.first_pcm.duration` from `tts_request_at` (set at the `Speak` send); `voice.media.send` span + `voice.media.first_send.duration` (first PCM → first `io.send_bytes`); the existing `voice tts first audio ms` log becomes the `voice.turn.start_to_first_audio` event and `voice.turn.start_to_first_audio` histogram (turn start → first audio), never labeled TTS.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_tts_metrics.py
import asyncio

from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum


def test_tts_first_pcm_is_measured_from_the_speak_request(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    # auto_audio=False lets us delay the first PCM chunk after the Speak send.
    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3", auto_audio=False) as (fake, io):
            await _start_turn(io)
            await io.wait_until(lambda: any(c["type"] == "Speak" for c in fake.commands))
            await asyncio.sleep(0.05)
            fake.push_tts(b"\x01\x02" * 512)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_count(reader, "voice.tts.first_pcm.duration") == 1
    assert histogram_sum(reader, "voice.tts.first_pcm.duration") >= 0.04
    assert histogram_count(reader, "voice.media.first_send.duration") == 1
    assert histogram_count(reader, "voice.turn.start_to_first_audio") == 1
    assert any(s.name == "voice.media.send" for s in exporter.get_finished_spans())
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_tts_metrics.py -q`
Expected: FAIL — the new histograms are absent.

- [ ] **Step 3: Add the reply timing fields and record at first PCM / first send**

Add nullable timing fields to `_ReplyState` (`tts_request_at`, `first_pcm_at`, `first_pcm_recorded: bool = False`, `first_send_at`). In `speak()`, immediately before `await send_provider(tts, json.dumps({"type": "Speak", "text": piece}))`, set `current_reply.tts_request_at = time.monotonic()` (guard `current_reply is not None`). In `receive_tts`, the first time audio is accepted for a reply and `not current_reply.first_pcm_recorded`, record `voice_metrics.record_duration("voice.tts.first_pcm.duration", time.monotonic() - current_reply.tts_request_at)` if `tts_request_at` is set, and set `first_pcm_at`/`first_pcm_recorded`. Replace the `logger.info("voice tts first audio ms=...")` block with `telemetry.log_event("voice.turn.start_to_first_audio", duration_ms=...)` plus `voice_metrics.record_duration("voice.turn.start_to_first_audio", (time.monotonic() - turn_started_at))`. In `send_audio`, on the reply's first successful send record `voice.media.first_send.duration` from `first_pcm_at`, and wrap **only that first** `io.send_bytes` in `with telemetry.span("voice.media.send", playback_id=...):`. Open the span once per reply (not once per 32 KB chunk) so a long reply does not flood the exporter; `playback_id` is a valid span attribute (it is in PR 1's `ALLOWED_ATTRIBUTES`) but is intentionally absent from `METRIC_LABELS`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_tts_metrics.py tests/test_voice_turn_state.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/deepgram_audio.py backend/tests/test_voice_tts_metrics.py
git commit -m "feat: measure tts first pcm from speak send and relabel turn start log"
```

---

### Task 8: End-of-speech proxy histograms

**Files:**
- Modify: `backend/app/deepgram_audio.py` (`receive_stt` Nova/Flux/UtteranceEnd paths; `begin_reply`; `send_audio`)
- Test: `backend/tests/test_voice_eos_proxies.py`

**Interfaces:**
- Consumes: `voice_metrics.record_duration`.
- Produces (each a labeled local-monotonic proxy, recorded once per utterance/reply):
  - `voice.stt.endpoint.duration` — last locally observed word/result for the utterance → `admit_final`.
  - `voice.stt.utterance_end.delay` — provider end-of-turn event (`UtteranceEnd`/Flux `EndOfTurn`) observed → turn admitted.
  - `voice.turn.provider_eos_to_first_audio.duration` — provider EOS observed → first audio sent.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_eos_proxies.py
import asyncio

from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, histogram_count, histogram_sum


def test_injected_endpoint_and_eos_delays_are_exposed(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            await _start_turn(io)
            # A word is recognized, then the provider's endpointing window elapses
            # before the final transcript and UtteranceEnd arrive.
            fake.push_stt({"type": "SpeechStarted"})
            fake.push_stt({"type": "Results", "is_final": False,
                           "channel": {"alternatives": [{"transcript": "when does"}]}})
            await asyncio.sleep(0.05)
            fake.push_stt({"type": "Results", "is_final": True, "speech_final": True,
                           "channel": {"alternatives": [{"transcript": "when does the pool close"}]}})
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_sum(reader, "voice.stt.endpoint.duration") >= 0.04
    assert histogram_count(reader, "voice.stt.utterance_end.delay") >= 1
    assert histogram_count(reader, "voice.turn.provider_eos_to_first_audio.duration") == 1
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_eos_proxies.py -q`
Expected: FAIL — the three histograms are absent.

- [ ] **Step 3: Track the local cues and record the proxies**

In `receive_stt`, set a local `last_word_seen_at = time.monotonic()` whenever a non-empty `Results` transcript is processed and a fresh utterance is active; on the final/`speech_final` path (and Flux `EndOfTurn`) set a local `provider_eos_at` before calling `admit_final`, and record `voice.stt.endpoint.duration = admit_monotonic - last_word_seen_at` (skip when no prior word was seen — do not record a fabricated 0). Record `voice.stt.utterance_end.delay = admit_monotonic - eos_event_monotonic` on the `UtteranceEnd`/`EndOfTurn` path. Store `provider_eos_at` for the reply in `begin_reply`; in `send_audio`, the first time audio is sent for the reply record `voice.turn.provider_eos_to_first_audio.duration = first_send_monotonic - provider_eos_at` once. Add a comment on each metric naming it a proxy whose offset from the acoustic gate (the 1,200 ms benchmark) is documented on the dashboard.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_eos_proxies.py tests/test_voice_turn_state.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/deepgram_audio.py backend/tests/test_voice_eos_proxies.py
git commit -m "feat: record labeled end-of-speech proxy histograms"
```

---

### Task 9: LLM provider-error counter and stage span in the runtime bridge

**Files:**
- Modify: `backend/app/runtime_stream.py` (`turn_events.run`)
- Test: `backend/tests/test_voice_llm_stage.py`

**Interfaces:**
- Consumes: `telemetry.span`, `telemetry.log_event`, `voice_metrics.increment`.
- Produces: a `voice.llm` span around `process_message` inside `run()` (context survives `copy_context().run` in the executor pool — do not remove that wrapper), and `voice.provider.errors{provider="llm",stage="llm"}` on the unexpected-exception path alongside the existing `voice.turn.failed` event.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_llm_stage.py
import asyncio

from voice_metrics_fixture import enable_voice_telemetry, counter_value


def test_llm_failure_counts_a_provider_error(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def collect():
        from app import runtime_stream

        def explode(*_args, **_kwargs):
            raise RuntimeError("provider down")

        monkeypatch.setattr(runtime_stream, "resolve_runtime", lambda *_a, **_k: object())
        monkeypatch.setattr(runtime_stream, "resolve_agent", lambda *_a, **_k: object())
        monkeypatch.setattr(runtime_stream, "process_message", explode)
        monkeypatch.setattr(runtime_stream, "TenantSession", lambda *_a, **_k: _NullCtx())
        async for _event in runtime_stream.turn_events(None, "ses_test", "ws_demo", "hi",
                                                       cancellable_llm=True):
            pass

    class _NullCtx:
        def __enter__(self): return type("S", (), {"info": {}})()
        def __exit__(self, *_a): return False

    asyncio.run(collect())
    assert counter_value(reader, "voice.provider.errors", provider="llm", stage="llm") == 1
    assert any(s.name == "voice.llm" for s in exporter.get_finished_spans())
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_llm_stage.py -q`
Expected: FAIL — no `voice.llm` span and the counter is 0.

- [ ] **Step 3: Instrument `run()`**

Wrap the `resolve_runtime`/`resolve_agent`/`process_message` block in `with telemetry.span("voice.llm", session_ref=session_ref(session_id)):`. In the `except Exception` branch, add `voice_metrics.increment("voice.provider.errors", provider="llm", stage="llm")` next to the existing `log_event("voice.turn.failed", ...)`. Keep the `finally: voice_llm_request.reset(token)`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_llm_stage.py tests/test_voice_log_migration.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/runtime_stream.py backend/tests/test_voice_llm_stage.py
git commit -m "feat: record llm stage span and provider error in the runtime bridge"
```

---

### Task 10: Manual Pipecat bridge span

**Files:**
- Modify: `backend/app/voice_pipeline.py` (`pipecat_turn_events`)
- Test: `backend/tests/test_voice_pipecat_bridge.py`

**Interfaces:**
- Consumes: `telemetry.span`, `voice_metrics.record_duration`.
- Produces: one manual `voice.pipecat.bridge` span and `voice.pipecat.bridge.duration` around the whole `pipecat_turn_events` call. **No** `setup_tracing`, no `enable_trace`/`enable_turn_tracking` changes.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_pipecat_bridge.py
import asyncio

import pytest

from voice_metrics_fixture import enable_voice_telemetry, histogram_count

pytest.importorskip("pipecat")


def test_pipecat_bridge_span_wraps_the_turn_and_closes(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        from app.voice_pipeline import pipecat_turn_events

        async def fake_runner(_engine, _session, _workspace, _text, **_options):
            yield {"type": "assistant.completed",
                   "message": {"id": "m", "role": "agent", "text": "hi", "time": "",
                               "tool_name": None, "tool_status": None, "latency_ms": None},
                   "citations": [], "tool_calls": [], "guardrails": [],
                   "provider": "openai-compatible", "provider_error": None,
                   "took_ms": 1, "session_status": "active", "workflow_state": {}}

        monkeypatch.setattr("app.voice_pipeline.turn_events", fake_runner)
        async for _event in pipecat_turn_events(None, "ses_test", "ws_demo", "hi", guard=None):
            pass

    asyncio.run(run())
    assert histogram_count(reader, "voice.pipecat.bridge.duration") == 1
    assert any(s.name == "voice.pipecat.bridge" for s in exporter.get_finished_spans())
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_pipecat_bridge.py -q`
Expected: FAIL — no bridge span; if Pipecat is absent the test is skipped (`importorskip`).

- [ ] **Step 3: Wrap the bridge**

In `pipecat_turn_events`, open `with telemetry.span("voice.pipecat.bridge") as bridge:` around the runner lifecycle (from `runner.add_workers` through the yield loop) and record `voice_metrics.record_duration("voice.pipecat.bridge.duration", ...)` in a `finally` so cancellation still closes the span and records the duration. Do not configure any Pipecat tracer.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_pipecat_bridge.py -q`
Expected: 1 passed (or skipped when Pipecat is unavailable, recorded as pending).

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_pipeline.py backend/tests/test_voice_pipecat_bridge.py
git commit -m "feat: add a manual pipecat bridge span around the worker turn"
```

---

### Task 11: Local divergent path mapping

**Files:**
- Modify: `backend/app/api/routes/runtime.py` (`_stream_audio` local `LocalAudioPipeline` branch, lines ~524–560; the direct `stream_deepgram` call, line ~492)
- Test: `backend/tests/test_voice_local_stage_mapping.py`

**Interfaces:**
- Consumes: `telemetry.span`, `telemetry.log_event`, `voice_metrics.increment`.
- Produces: `stream_deepgram(..., channel="browser", execution_mode="local")` on the local Deepgram path; stage-mapped wrapper spans around `LocalAudioPipeline.push_audio` (STT stage), `push_text` (LLM stage), and `say` (TTS stage) using the same `voice.stt`/`voice.llm`/`voice.tts` names, plus `voice.provider.errors{provider,stage}` on pipeline start failure. `LocalAudioPipeline` internals (`audio_pipeline.py`) are outside this PR's file scope and are treated as a labeled proxy.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_local_stage_mapping.py
import asyncio

from voice_metrics_fixture import enable_voice_telemetry


def test_local_pipeline_stages_use_the_shared_names(monkeypatch):
    exporter, _reader = enable_voice_telemetry()
    recorded: list[str] = []

    import app.api.routes.runtime as route
    from app import telemetry

    real_span = telemetry.span

    def spy(name, *args, **kwargs):
        recorded.append(name)
        return real_span(name, *args, **kwargs)

    monkeypatch.setattr(route, "span", spy, raising=False)

    class FakePipeline:
        sample_rate = 16000
        async def start(self): return None
        async def push_audio(self, _audio): return None
        async def push_text(self, _text): return None
        async def say(self, _text): return None
        async def interrupt(self, _request_id=None): return None
        async def stop(self): return None

    monkeypatch.setattr("app.audio_pipeline.LocalAudioPipeline", lambda **_kw: FakePipeline())

    # Drive the route with a fake websocket that yields one audio frame then disconnects.
    # Assert the recorded stage names include voice.stt / voice.llm / voice.tts.
    asyncio.run(_drive(route, recorded))
    assert {"voice.stt", "voice.llm", "voice.tts"} <= set(recorded)
```

`_drive` is a small helper in the test that constructs a fake websocket (mirroring the `_stream_audio` contract: `accept`, `receive` returning one bytes frame then `websocket.disconnect`, `send_json`, `send_bytes`, `query_params`) and awaits `route._stream_audio(ws, "ses_test", "ws_demo")`.

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_local_stage_mapping.py -q`
Expected: FAIL — the stage names are not recorded.

- [ ] **Step 3: Wrap the local pipeline calls and tag the local transport**

Pass `channel="browser"`, `execution_mode="local"` to the direct `stream_deepgram` call. Around the `LocalAudioPipeline` object, add three thin async wrappers (`_stt(await pipeline.push_audio(audio))`, `_llm(await pipeline.push_text(text))`, `_tts(await pipeline.say(greeting))`) that open `voice.stt`/`voice.llm`/`voice.tts` and record their durations; on the `pipeline.start()` failure path also `voice_metrics.increment("voice.provider.errors", provider="local", stage="stt")` (bounded provider/stage labels). Add a comment that these are boundary proxies because the ffmpeg-whisper/flite work happens inside `LocalAudioPipeline`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_local_stage_mapping.py tests/test_voice_readiness.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/routes/runtime.py backend/tests/test_voice_local_stage_mapping.py
git commit -m "feat: map the local audio pipeline onto shared voice stage names"
```

---

### Task 12: Worker turn attributes, admission link, and ownership/stale counters

**Files:**
- Modify: `backend/app/voice_worker.py` (`InternalVoiceIO.receive` stale path, `_voice_socket` admission + `stream_deepgram` call)
- Test: `backend/tests/test_voice_worker_turn_attrs.py`

**Interfaces:**
- Consumes: `telemetry.span`, `telemetry.Link` (via `opentelemetry.trace`), `voice_metrics.increment`.
- Produces: `stream_deepgram(..., channel=<handshake header or "worker_preview">, execution_mode="worker", admission_links=[Link(admission.get_span_context())])`; `voice.stale_audio.discarded{reason="stale_generation"}` on the stale-generation path; `voice.ownership.losses` when the guard is lost.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_worker_turn_attrs.py
import asyncio

from voice_metrics_fixture import enable_voice_telemetry, counter_value
from test_voice_admission_tracing import FakeSocket, _claims  # reused doubles, not edited


def test_stale_generation_is_counted(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    class Socket:
        def __init__(self):
            self.sent = []
        async def receive(self):
            return {"type": "websocket.receive", "bytes": b"\x00\x00" + b"\x01\x02"}
        async def send_text(self, _data):
            return None

    async def run():
        from app.voice_worker import InternalVoiceIO, OwnershipGuard

        io = InternalVoiceIO(Socket(), generation=1, guard=OwnershipGuard(
            __import__("time").time() + 30, "ses", "w1", 1))
        try:
            await io.receive()
        except Exception:
            pass

    asyncio.run(run())
    assert counter_value(reader, "voice.stale_audio.discarded", reason="stale_generation") == 1
```

Also assert (in a second test) that `_voice_socket` passes an `admission_links` link whose trace id equals the injected `traceparent` by monkeypatching `app.voice_worker.stream_deepgram` to capture its kwargs (reusing `FakeSocket` from PR 1's `test_voice_admission_tracing.py`).

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_worker_turn_attrs.py -q`
Expected: FAIL — counters are 0 / `stream_deepgram` receives no `admission_links`.

- [ ] **Step 3: Plumb the channel, execution mode, and admission link**

Inside the `with span("voice.worker.admission", ...) as admission:` block, capture `admission_link = Link(admission.get_span_context())` before the block closes (the span is closed before `stream_deepgram` runs). Read `channel = websocket.headers.get("x-oneone-channel") or "worker_preview"`. Call `stream_deepgram(io, ..., channel=channel, execution_mode="worker", admission_links=[admission_link])`. In `InternalVoiceIO.receive`, on the stale-generation raise add `voice_metrics.increment("voice.stale_audio.discarded", reason="stale_generation")`. Where the guard is lost (`guard.lost` / `VoiceOwnershipLost`), add `voice_metrics.increment("voice.ownership.losses")`. Keep `channel` bounded to the spec enum; an unexpected header value falls back to `worker_preview`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_worker_turn_attrs.py tests/test_voice_admission_tracing.py tests/test_voice_workers.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_worker.py backend/tests/test_voice_worker_turn_attrs.py
git commit -m "feat: pass worker channel and admission link into the turn trace"
```

---

### Task 13: Gateway channel header and admission/reconnect counters

**Files:**
- Modify: `backend/app/voice_gateway.py` (`_handshake_headers`, `relay_voice_session` admission loop)
- Test: `backend/tests/test_voice_gateway_relay_metrics.py`

**Interfaces:**
- Consumes: `voice_metrics.increment`, existing admission spans.
- Produces: `_handshake_headers(settings, *, proof, output_rate, context=None, channel: str = "worker_preview") -> dict[str, str]` adding `X-OneOne-Channel`; `voice.worker.admissions{outcome}` counted once per terminal admission result; `voice.relay.reconnects{outcome}` per retried attempt. The existing `test_voice_gateway_tracing.py::test_handshake_headers_carry_admission_traceparent` must still pass unchanged (new parameter has a default).

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_voice_gateway_relay_metrics.py
import asyncio

from voice_metrics_fixture import enable_voice_telemetry, counter_value


def test_handshake_header_carries_a_bounded_channel(monkeypatch):
    from app.core.config import get_settings
    from app.voice_gateway import _handshake_headers

    headers = _handshake_headers(get_settings(), proof="p", output_rate=16000,
                                 context=None, channel="carrier")
    assert headers["X-OneOne-Channel"] == "carrier"
    # Default stays compatible with older callers.
    assert _handshake_headers(get_settings(), proof="p", output_rate=16000,
                              context=None)["X-OneOne-Channel"] == "worker_preview"


def test_retried_relay_attempts_count_reconnects(monkeypatch):
    _exporter, reader = enable_voice_telemetry()
    # Reuse the PR 1 admission-failure driving pattern: list_workers returns
    # candidates, admit succeeds, connect raises OSError for every attempt.
    asyncio.run(_drive_failing_relay(monkeypatch))
    assert counter_value(reader, "voice.relay.reconnects", outcome="connect_failed") >= 1
```

`_drive_failing_relay` mirrors `test_voice_gateway_tracing.py::test_each_retry_is_an_attempt_span` (monkeypatching `list_workers`, `admit_voice_session`, `sign_assignment`, `bind_assignment`, `generation_floor`, `release_voice_session`, and `connect`). Imported doubles only; do not edit the PR 1 test.

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_gateway_relay_metrics.py -q`
Expected: FAIL — `KeyError: 'X-OneOne-Channel'` and the reconnect counter is 0.

- [ ] **Step 3: Add the header and the counters**

Add `channel: str = "worker_preview"` to `_handshake_headers` and set `headers["X-OneOne-Channel"] = channel` (bounded to the enum; unknown values fall back). In `relay_voice_session`, determine the channel from the relayed socket type: a `TwilioMediaStreamIO` (or a socket advertising `expects_playback_ack` with the carrier marker) → `"carrier"`, otherwise `"worker_preview"`; pass it to `_handshake_headers`. Count `voice.relay.reconnects{outcome=<failure kind>}` on each failed candidate attempt (`connect_failed`, `handshake_rejected`, `timeout`) and `voice.worker.admissions{outcome=<terminal admission outcome>}` exactly once on the terminal result (`admitted` or the admission reason). Do not count reconnect attempts as admissions.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_gateway_relay_metrics.py tests/test_voice_gateway_tracing.py tests/test_voice_delivery.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_gateway.py backend/tests/test_voice_gateway_relay_metrics.py
git commit -m "feat: tag gateway handshake channel and count admission and reconnect outcomes"
```

---

### Task 14: Carrier playback span, mark duration, and mark outcome

**Files:**
- Modify: `backend/app/carrier_media.py` (`TwilioMediaStreamIO` drain mark, `_confirm_playback_mark`, `_await_playback_drain`)
- Test: `backend/tests/test_carrier_mark_metrics.py`

**Interfaces:**
- Consumes: `telemetry.span`, `voice_metrics.record_duration`, `voice_metrics.increment`.
- Produces: a stored final-outbound timestamp on the drain mark; `voice.carrier.mark.duration` (final outbound PCM → mark echo, local monotonic) and `voice.carrier.marks{outcome}` for `drained`/`after_clear`/`timeout`; a `voice.carrier.playback` span per reply.

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_carrier_mark_metrics.py
import asyncio
import json

from test_carrier_media import _MarkSocket, _media_io
from voice_metrics_fixture import enable_voice_telemetry, counter_value, histogram_count


def test_carrier_mark_echo_records_duration_and_outcome():
    exporter, reader = enable_voice_telemetry()

    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed"})
        mark = socket.sent[-1]
        reader_task = asyncio.create_task(io.receive())
        await socket.incoming.put({"type": "websocket.receive", "text": json.dumps(
            {"event": "mark", "mark": {"name": mark["mark"]["name"]}})})
        await asyncio.sleep(0.01)
        reader_task.cancel()
        await asyncio.gather(reader_task, return_exceptions=True)

    asyncio.run(run())
    assert histogram_count(reader, "voice.carrier.mark.duration") == 1
    assert counter_value(reader, "voice.carrier.marks", outcome="drained") == 1
    assert any(s.name == "voice.carrier.playback" for s in exporter.get_finished_spans())
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_carrier_mark_metrics.py -q`
Expected: FAIL — the histogram/counter/span are absent.

- [ ] **Step 3: Timestamp the drain mark and record the results**

Extend the drain-mark record with the final outbound `time.monotonic()` (set when the mark is queued in `send_json` after the final `_send_mulaw`). In `_confirm_playback_mark`, record `voice.carrier.mark.duration` from that timestamp and `voice.carrier.marks{outcome="drained"}`; in the `audio.interrupted`/clear path record `outcome="after_clear"`; in `_await_playback_drain` on `TimeoutError` record `outcome="timeout"`. Open a `voice.carrier.playback` span around the `audio.started`→mark completion for a reply (store the context/timestamp on the IO) and close it in `finally`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_carrier_mark_metrics.py tests/test_carrier_media.py -q`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/carrier_media.py backend/tests/test_carrier_mark_metrics.py
git commit -m "feat: measure carrier playback mark duration and outcome"
```

---

### Task 15: Independent fault-injection suite and comparable stage names

**Files:**
- Test: `backend/tests/test_voice_fault_injection.py`
- (No production changes; this task proves Tasks 4–14 and may reveal gaps to fix in the owning task.)

**Interfaces:**
- Consumes: the metric names from Tasks 1–14; `FakeSpeech`/`voice_session` from `test_voice_turn_state.py`; `FeedBrowser`/`FeedWorker`/`_admission`/`_start_relay`/`_ready` from `test_voice_delivery.py`; `_MarkSocket`/`_media_io` from `test_carrier_media.py`.
- Produces: four independent fault tests (STT, LLM, TTS, relay) that each assert one affected stage, one terminal outcome (never a completion for cancellation), and that the opened span closed; plus a cross-transport test asserting each path's own stage set.

- [ ] **Step 1: Write the failing tests**

```python
# backend/tests/test_voice_fault_injection.py
import asyncio

from test_voice_turn_state import _finished_reply, _start_turn, voice_session
from voice_metrics_fixture import enable_voice_telemetry, counter_value, histogram_sum


def test_injected_stt_failure_exposes_stage_and_fails_the_turn(monkeypatch):
    exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, stt_model="nova-3") as (fake, io):
            fake.push_stt({"type": "Error"})
            # The STT socket error closes the transport as a provider failure.
            await _drain_transport(io)

    asyncio.run(run())
    assert counter_value(reader, "voice.provider.errors", provider="deepgram", stage="stt") >= 1
    assert all(s.end_time is not None for s in exporter.get_finished_spans())


def test_injected_llm_delay_shows_in_the_llm_stage(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def slow(_engine, _session, _workspace, text, **_options):
        await asyncio.sleep(0.06)
        yield {"type": "assistant.delta", "text": "hello"}
        yield _completed(text)

    async def run():
        async with voice_session(monkeypatch, turn_runner=slow) as (fake, io):
            await _start_turn(io)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_sum(reader, "voice.llm.first_delta.duration") >= 0.05
    assert counter_value(reader, "voice.turn.completions") == 1


def test_injected_tts_delay_shows_in_the_tts_stage(monkeypatch):
    _exporter, reader = enable_voice_telemetry()

    async def run():
        async with voice_session(monkeypatch, auto_audio=False) as (fake, io):
            await _start_turn(io)
            await io.wait_until(lambda: any(c["type"] == "Speak" for c in fake.commands))
            await asyncio.sleep(0.06)
            fake.push_tts(b"\x01\x02" * 512)
            await _finished_reply(io, 0)

    asyncio.run(run())
    assert histogram_sum(reader, "voice.tts.first_pcm.duration") >= 0.05


def test_injected_relay_failure_shows_in_gateway_stage(monkeypatch):
    _exporter, reader = enable_voice_telemetry()
    asyncio.run(_drive_failing_relay(monkeypatch))  # shared with Task 13
    assert counter_value(reader, "voice.relay.reconnects", outcome="connect_failed") >= 1
    assert counter_value(reader, "voice.worker.admissions", outcome="unavailable") == 1
```

Plus:
- `test_cancelled_reply_is_not_completed_and_keeps_its_playback_id` — interrupt mid-reply, assert `voice.turn.cancellations == 1`, `voice.turn.completions == 0`, and the interrupted `playback_id` differs from the next turn's `audio.started` id.
- `test_stage_names_match_across_local_and_worker_paths` — run the local path (`_stream_audio` local branch, Task 11) and the worker path (`stream_deepgram(..., execution_mode="worker")`), and assert each path's own set: the local fallback emits `voice.stt`/`voice.llm`/`voice.tts`, while the worker path adds `voice.media.send` and `voice.turn`.

`_drain_transport` and `_completed` are tiny local helpers (the latter mirrors `test_voice_turn_state._completed`).

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_fault_injection.py -q`
Expected: FAIL on the assertions not yet satisfied by the owning tasks; fix each in its owning task (Tasks 4–14), not here.

- [ ] **Step 3: Fix any gaps in the owning task**

If a fault test fails because a stage is not observable, return to the owning task, amend its implementation and its focused test, and re-run. Do not add hidden production code in this test-only task.

- [ ] **Step 4: Run the fault suite and the voice regression slice**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_fault_injection.py -q`
Expected: all passed.
Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_turn_state.py tests/test_voice_delivery.py tests/test_carrier_media.py tests/test_voice_turns.py tests/test_voice_barge_in_policy.py tests/test_voice_admission_tracing.py tests/test_voice_gateway_tracing.py -q`
Expected: all passed (no PR 1 or transport regression).

- [ ] **Step 5: Commit**

```bash
git add backend/tests/test_voice_fault_injection.py
git commit -m "test: inject stt, llm, tts and relay faults and assert one outcome"
```

---

## PR 2 acceptance

- Injecting STT, LLM, TTS, and relay delays/failures independently exposes the affected stage
  (`voice.stt.*`, `voice.llm.*`, `voice.tts.*`, gateway reconnect/admission), records exactly one
  terminal outcome, and leaves every opened span closed (Tasks 4–15).
- A cancelled reply increments `voice.turn.cancellations`, never `voice.turn.completions`, and its
  `playback_id` is never reassigned to the next turn (Tasks 5, 15).
- Local preview, worker preview, and carrier share the `voice.stt`/`voice.llm`/`voice.tts` stage names;
  the shared transport additionally emits `voice.media.send` and `voice.turn`, and the cross-transport
  test asserts each path's set rather than a union (Tasks 11–13, 15).
- Local fallback parity: the Pipecat/ffmpeg local path emits `voice.stt`, `voice.llm`, and
  `voice.tts` only; `voice.media.send` and `voice.turn` are owned by the shared Deepgram transport,
  so the cross-transport test asserts each path's own set (Task 11 covers boundary proxies).
- Histograms are in seconds with the 1.2 s bucket, metric labels are low cardinality only, and all
  durations are single-process monotonic deltas (Tasks 1–8).
- The three PR 1 INFO logs, `voice_turns.py:102` queue wait, and `runtime.py:996` `took_ms` are reused
  as measurement sources with no duplicated record (Tasks 2, 6, 7).
- `voice.pipecat.bridge` is a manual span; Pipecat native tracing is never enabled (Task 10).
- Every new call site is a safe no-op with telemetry disabled, and PR 1 plus transport suites still
  pass (Tasks 1–15).
