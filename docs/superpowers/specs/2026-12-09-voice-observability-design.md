# Voice pipeline observability — design

Date: 2026-12-09
Status: awaiting approval
Source handoff: `docs/HANDOFF_VOICE_OBSERVABILITY.md`

## Intent and why

When a voice reply fails, stalls, is interrupted, or plays choppily, an operator must be able to
find the affected turn and say **where** it broke: speech detection, an STT/LLM/TTS provider, the
gateway relay, or browser/carrier playback. The same instrumentation must show whether ordinary
browser turns meet the existing p95 target of **under 1,200 ms from end of caller speech to audible
reply**.

Today the system has partial local timing (three INFO logs in `deepgram_audio.py`, a Prometheus
request counter, a browser playback counter, carrier marks) but no correlation across processes,
no stage histograms, no playback summaries, and no release dashboard. This design adds one
application-owned OpenTelemetry layer that records each observation **once**, at the boundary that
already owns it.

## Goals

1. One tracer provider and one meter provider per process (`oneone-api`, `oneone-voice-worker`),
   initialized after startup, off until a Collector endpoint is configured.
2. Structured JSON logs to stdout with `trace_id`/`span_id` and opaque cross-process IDs.
3. A short admission span per voice session, W3C trace context injected on the authenticated
   gateway→worker WebSocket handshake, and a separate bounded trace per accepted turn.
4. Stage spans and one histogram per measured duration (seconds), plus outcome counters so p95 is
   always paired with completion rate.
5. Per-playback summaries from the browser and carrier delivery timing on the server.
6. A dashboard contract, alert rules, runbook, and a canary procedure with an explicit release gate.
7. Telemetry never makes a call worse: disabled, slow, or unreachable telemetry leaves audio flowing.

## Non-goals

- Changing Pipecat frame behavior or enabling Pipecat native turn tracing in this rollout.
- A browser-side OpenTelemetry SDK; the browser reports a bounded JSON summary over the existing
  authenticated voice connection.
- Capturing audio, transcripts, prompts, model replies, tool inputs/outputs, phone numbers, names,
  auth headers, URLs/query strings, provider keys, or raw exception text.
- Replacing the existing Prometheus `/metrics` scrape (it stays).
- A managed vendor backend; the deployment's existing backend is used, with a local
  Collector + Jaeger profile for verification.

## Anti-goals

- Any telemetry path that can block, delay, or fail a turn.
- Per-chunk or per-frame diagnostics in production logs.
- High-cardinality metric labels (`session_id`, `turn_id`, `playback_id`, model name, voice name).
- Inferring a cross-machine duration by subtracting local timestamps.
- A cancelled reply counted as a completed reply, or its `playback_id` reassigned to the next turn.

## Constraints (verified, not assumed)

- Pipecat is locked to **1.14.0**. Its `setup_tracing()` calls `trace.set_tracer_provider(...)`
  globally (`pipecat/utils/tracing/setup.py:76`) but **is never called inside Pipecat**. Its native
  `TurnTraceObserver` uses `trace.get_tracer("pipecat.turn")` and does not create a provider. We
  therefore never call `setup_tracing()`; enabling `enable_tracing=True` later is safe but out of
  scope.
- **FastAPI ships native OTel auto-configure** (`fastapi/telemetry/_runtime.py:162,167`) that calls
  `set_tracer_provider` when `FASTAPI_OTEL_AUTO_CONFIGURE=true` or
  `telemetry={"auto_configure": True}`. It defaults off; we must assert it stays off (or set our
  provider first) so FastAPI cannot win the one-shot.
- `trace.set_tracer_provider` / `metrics.set_meter_provider` are **set-once**; a second call logs a
  warning and is a no-op. `OTEL_PYTHON_TRACER_PROVIDER` must be unset.
- With no provider, spans are `NonRecordingSpan` (`is_recording=False`) and all calls are safe
  no-ops. `NonRecordingSpan` still carries a valid `SpanContext`, so handshake propagation works
  even with export disabled.
- `opentelemetry-api 1.45.1` is present transitively. Pin
  `opentelemetry-sdk==1.45.1` and `opentelemetry-exporter-otlp-proto-http==1.45.1` so the API stays
  at 1.45.1. Do **not** take uv's default 1.46.1 bump.
- Context propagation: `asyncio.create_task` and `asyncio.to_thread` copy context;
  **`loop.run_in_executor(pool, fn)` does not** unless wrapped with
  `copy_context().run` (`runtime_stream.py` already does this — keep it).
- `websockets` 16.1.1 exposes `additional_headers` on `connect()`.
- Loguru 0.7.3 is a Pipecat dependency; it adds one stderr sink at import and is used in ~547
  modules. `pipecat.runner.run()` re-adds sinks, so we must not route through that runner after
  bridging.
- The existing three timing logs must be reused, not duplicated:
  `voice tts first audio ms` (~`deepgram_audio.py:936`), `voice turn first delta ms` (~1085),
  `voice turn llm complete ms` (~1101); queue wait is `voice_turns.py:102`; runtime `took_ms` is
  `runtime.py:996`.
- **All three transports converge inside `stream_deepgram`** (API/browser local, worker preview,
  carrier), so stage names can match. The in-process `LocalAudioPipeline` (ffmpeg-whisper/flite) is
  the only divergent path and needs its own stage mapping.
- The Compose `backend` image builds with `INSTALL_AUDIO` unset, so Pipecat is **not** installed and
  local audio is unavailable there today. OTel dependencies go in **core** dependencies, not the
  `audio` extra. Only Pipecat bridge/pipeline spans are gated by `find_spec("pipecat")`;
  `stream_deepgram` stage spans are unconditional because `deepgram_audio.py` does not import
  Pipecat.
- `voice_worker.py` currently configures no logging, so its INFO records can be dropped. JSON logging
  must be initialized once in both apps and uvicorn given `log_config=None`.
- Browser player schedules on `AudioContext.currentTime`; `voice-timeline.ts` uses
  `performance.now()` and has **no callers** in the shipped `src/` tree. The two clocks need a
  measured offset before any cross-clock pairing.
- `turn_id` is not currently threaded to the player (only `playback_id`).
- Carrier has no stored send/completion timestamp, so time-to-final-mark needs one.
- `CallerSpeechPolicy` in `voice_barge_in.py` is referenced only by tests; the live path imports
  just `delivery_note`. Interruption counters must reflect what is actually wired, not a policy that
  never runs.
- Docker CLI exists but the daemon is stopped, so live Collector/Jaeger verification is deferred
  until Docker Desktop runs.

## Approaches considered

**Overall instrumentation**

- **A (chosen): application-owned manual OTel** with a single `app/telemetry.py` facade. Matches the
  handoff, keeps content out by construction, works across all three transports, and does not
  depend on Pipecat's evolving native tracing.
- B: make Pipecat native tracing primary. Rejected — 1.14.0 coverage is partial, turn tracking is
  currently disabled, and native spans are not proven to exclude content or emit each stage once.
- C: custom Prometheus metrics plus ad-hoc log fields. Rejected — no cross-process traces, no
  standard semantic conventions, and the release gate needs span correlation.

**Cross-process correlation**

- **A (chosen):** short gateway admission span → inject `traceparent`/`tracestate` on the
  authenticated gateway→worker WebSocket handshake → worker extracts only after auth; one separate
  bounded trace per turn, linked to the admission span; join by `session_ref` + `turn_id` +
  `playback_id`.
- B: one long-lived trace per session. Rejected — a turn must close and export while the call stays
  open.
- C: IDs only, no propagation. Rejected — loses the parent chain the failed-admission acceptance
  test needs.

**Browser/carrier summary**

- **A (chosen):** new bounded `playback.summary` message behind a new `playback_summary` capability
  flag, leaving `playback.progress` untouched for older clients.
- B: overload `playback.progress`. Rejected — risks the strict parser and rolling deploys.
- C: server-only estimates. Rejected — loses underrun/overrun evidence.

**Redaction**

- **A (chosen):** allowlist at emission **and** Collector `redaction`/`attributes` processors, so
  sentinel tests assert both layers. (The handoff explicitly requires the second layer.)

**Sampling**

- **A (chosen):** `ParentBased(AlwaysOn)` default via `OTEL_TRACES_SAMPLER`; metrics independent of
  trace sampling; tail sampling documented but off. Staging starts with all traces.

**Local backend**

- **A (chosen):** Collector (contrib) + Jaeger all-in-one in an opt-in Compose profile.
- B: Collector only with debug exporter. Rejected — no trace viewer for operator walkthroughs.
- C: full Prometheus/Tempo/Grafana now. Deferred to the PR 4 dashboard profile (see below).

**Dashboard backend (call, flagged for veto)**

PR 4 needs a dashboard and alert rules. We keep the minimal verification profile as
Collector+Jaeger, and add a separate opt-in `dashboards` profile with Prometheus + Grafana whose
config is deployment-agnostic (Grafana JSON + PromQL). If the real deployment already has a
backend, only the JSON/PromQL artifacts are used. This is my call, not something the handoff
fixes; veto it and I will emit backend-agnostic dashboard JSON only.

## Design

### 1. Modules and lifecycle

- `backend/app/telemetry.py` — providers, resource, instruments, span helpers, attribute allowlist,
  ID derivation, propagation helpers, bounded flush/shutdown. Imports are lazy and guarded so a
  missing SDK is a no-op.
- `backend/app/logging_setup.py` — one JSON formatter, `configure_logging(service, settings)`,
  and a Loguru `InterceptHandler` installed once. Both `create_app` and `create_voice_worker_app`
  call it; uvicorn is passed `log_config=None`.
- `backend/app/observability.py` — unchanged Prometheus implementation.
- New settings in `backend/app/core/config.py` (env prefix `ONEONE_`):
  `otel_endpoint` (default `""` → export off), `otel_service_name`, `otel_headers` (auth header
  value, never logged), `otel_traces_sampler` (default `parentbased_always_on`),
  `otel_export_timeout_seconds` (default 5), `otel_trace_schedule_delay_ms` (default 5000),
  `otel_metric_interval_seconds` (default 30), `otel_console_export` (default false),
  `voice_playback_summary_sample_rate` (default 1.0 initially).

Startup: build `Resource` (`service.name`, `service.version` = build version or package version,
`deployment.environment`, `service.instance.id` = worker id or pid) → one `TracerProvider` with
`ParentBased` sampler and `BatchSpanProcessor(OTLPSpanExporter)` → one `MeterProvider` with
`PeriodicExportingMetricReader` → `trace.set_tracer_provider` / `metrics.set_meter_provider` exactly
once. Guard with a module-level `_initialized` flag and assert FastAPI auto-configure is off.

Shutdown: in the FastAPI lifespan `finally`, after worker sessions drain, `force_flush(timeout)` on
the tracer provider and `shutdown(timeout)` on the meter provider, each bounded (≤5 s total), then
return. Export failure is logged once at warning and never raised.

### 2. Structured logs

One JSON object per line, emitted through stdlib `logging` after the Loguru bridge. Required fields:
`event`, `severity`, `ts` (RFC3339), `service`, `service_version`, `environment`, `trace_id`,
`span_id`, `session_ref`, `turn_id`, `playback_id`, `channel`, `execution_mode`, `stage`,
`duration_ms`, `outcome`, `reason`, `worker_id`. Every field is copied from the allowlist; the
formatter refuses unknown keys.

- Stable event names: `voice.session.admitted`, `voice.session.closed`, `voice.turn.started`,
  `voice.turn.completed`, `voice.turn.cancelled`, `voice.turn.timeout`, `voice.turn.failed`,
  `voice.stage.failed`, `voice.playback.summary`, `voice.worker.drained`,
  `voice.telemetry.disabled`.
- Rate-limit repeating failures per `(event, reason)` with a token bucket; emit a suppressed-count
  field instead of per-frame lines.
- Bridge Loguru once: `logger.remove()`, add `InterceptHandler` that re-enters stdlib logging with
  the originating module name; verify `trace_id`/`span_id` survive the bridge.
- Keep the existing three timing logs as events, not as extra records.

**Logging scope — decided: root-wide JSON.** Every process log becomes one JSON stream with the
allowlisted structured fields, `exception.type` only (never `exc_info` text), and the existing voice
call sites that log session/workspace ids or raw error text migrated in the same change. There is
one ingestion route; a JSON-only collector can parse the whole stream.

### 3. Correlation and IDs

- `session_ref = base64url(HMAC-SHA256(key, "session:" + session_id))[:22]`, keyed by
  `ONEONE_SECRET_KEY` (falling back to `voice_worker_secret`, then unkeyed SHA-256). Deterministic
  in every process that holds the same secret, opaque in logs, and never a metric label.
- `turn_id` stays the existing per-session `t{n}` (greeting `greeting`). `playback_id` stays uuid4.
  Join key is `(session_ref, turn_id, playback_id)`.
- Gateway: start a short `voice.gateway.admission` span for the whole admit operation, with one
  child `voice.gateway.admission.attempt` span per worker candidate retry (attribute `attempt`,
  outcome). Inject the **admission** span's `traceparent` (and optional `tracestate`) into each
  handshake next to the auth/proof headers, so the worker session span is a child of the admission
  span regardless of which attempt succeeds. Count `voice.worker.admissions{outcome}` once for the
  terminal session result and `voice.relay.reconnects{outcome}` per retried attempt. Do not inject
  baggage.
- Worker: extract **only after** `_worker_auth` and assignment-proof verification. Make the worker
  session span a child of the admission span; put a **span link** to the admission `SpanContext` on
  each per-turn root span.
- Per turn (`stream_deepgram.run_turn`): start a new root trace `voice.turn` with attributes
  `session_ref`, `turn_id`, `channel`, `execution_mode`; close it in `finally` and record exactly one
  terminal outcome (completion, cancellation, timeout, failure). `playback_id` is attached when the
  reply is created and never moved to a later turn.
- Public browser and carrier boundaries start fresh context (extract nothing from the client).
- Playback events join by IDs, not by trace context.

### 4. Spans, histograms, counters

Static span names: `voice.gateway.admission`, `voice.worker.session`, `voice.turn`, `voice.stt`,
`voice.llm`, `voice.tts`, `voice.media.send`, `voice.pipecat.bridge`, `voice.playback`,
`voice.carrier.playback`.

One histogram per duration (unit seconds, explicit buckets including 0.05/0.1/0.2/0.3/0.5/0.75/
1.0/**1.2**/1.5/2.0/3.0/5.0):

| Histogram | Measures | Boundary |
| --- | --- | --- |
| `voice.stt.connect.duration` | STT socket open → ready | `stream_deepgram` open |
| `voice.stt.endpoint.duration` | last word end → final transcript | `_nova_result_end`/Flux end → `admit_final` |
| `voice.stt.utterance_end.delay` | provider end-of-turn event → turn admitted | `UtteranceEnd`/`EndOfTurn` → `turns.admit` |
| `voice.turn.queue_wait.duration` | admit → `turns.get` | `voice_turns.py:102` |
| `voice.llm.first_delta.duration` | request → first usable delta | existing `first_delta_at` |
| `voice.llm.complete.duration` | request → assistant completed | existing `started_at` |
| `voice.tts.first_pcm.duration` | synthesis request (`Speak` send) → first PCM | new `tts_request_at` at `deepgram_audio.py:~1037` |
| `voice.media.first_send.duration` | first PCM → first `io.send_bytes` | `send_audio` |
| `voice.turn.provider_eos_to_first_audio.duration` | provider end-of-turn → first audio sent | server-side **proxy**, see below |
| `voice.pipecat.bridge.duration` | `pipecat_turn_events` wall time | manual span |
| `voice.playback.duration` | first render → drain/clear (browser summary) | new message |
| `voice.playback.underrun.duration` | summed per reply | new message |
| `voice.carrier.mark.duration` | final outbound PCM → mark echo | carrier adapter |

Counters: `voice.turn.attempts`, `voice.turn.completions`, `voice.turn.cancellations`,
`voice.turn.timeouts`, `voice.turn.failures`, `voice.worker.admissions{outcome}`,
`voice.ownership.losses`, `voice.relay.reconnects{outcome}`, `voice.echo.suppressed`,
`voice.interruptions{decision}`, `voice.stale_audio.discarded{reason}`,
`voice.playback.summaries{status}`, `voice.playback.underruns`, `voice.playback.overruns`,
`voice.carrier.marks{outcome}`, `voice.provider.errors{provider,stage}`.

Gauges: `voice.sessions.active`, `voice.worker.active`, `voice.worker.capacity`.

Low-cardinality labels only: `channel` ∈ {browser, worker_preview, carrier}, `execution_mode` ∈
{local, worker}, `outcome` ∈ finite set, `provider` ∈ allowlist, `reason` ∈ allowlist, `codec`.
Model/voice names stay in restricted spans/logs, never metrics.

Durations use `time.perf_counter()`/`time.monotonic()` within a process. Spans close in `finally`.
No cross-process subtraction.

Outcome-once rule: a per-turn `recorded_outcome` guard; `CancelledError`, `TurnCancelled`, and
`VoiceOwnershipLost` map to cancellation/ownership-loss, never completion. `voice_turns` queue stats
and the three existing logs are reused, not re-recorded.

**End of caller speech vs. the release gate.** The 1,200 ms target is defined at the caller's
acoustic speech end, which the server cannot observe: `scripts/benchmark_voice.py` sets `speech_end`
when the caller's WAV ends, and the browser has no validated local speech-end reference today. The
server only sees the provider's end-of-turn event, which lags by the endpointing window
(`ONEONE_VOICE_ENDPOINTING_MS`, default 300 ms) and later still at `note_speech_end` (which is called
*inside* `admit_final`, so it is ~0 elapsed and must not be a histogram boundary).

Therefore:

- The **gate is measured by the client/acoustic harness** (benchmark_voice.py and the replay
  loopback), and its p95 is what the dashboard's "release target" panel reports. Server histograms
  are never presented as the gate.
- Server stages are kept distinct and explicitly labeled: `voice.stt.endpoint.duration` (last word →
  final), `voice.stt.utterance_end.delay` (provider EOS → admit), and
  `voice.turn.provider_eos_to_first_audio.duration` (provider EOS → first audio), each a **proxy**
  whose offset from the acoustic gate is documented on the dashboard.
- `voice.tts.first_pcm.duration` is measured from a new `tts_request_at` captured at the `Speak`
  send. The existing `voice tts first audio ms` log is measured from `turn_started_at`, so it is a
  combined LLM+TTS figure; it is kept as `voice.turn.start_to_first_audio` and must not be relabeled
  as TTS.

### 5. Browser summary and carrier delivery

New capability: `audio.ready.playback_summary = true` (absent = unsupported). New strict message:

```json
{
  "type": "playback.summary",
  "playback_id": "…",
  "turn_id": "t3",
  "status": "drained" | "stopped",
  "engine": "worklet" | "buffer",
  "sample_rate": 48000,
  "first_render_ms": 128.4,
  "engine_seconds": 4.21,
  "underruns": 2,
  "underrun_ms": 140,
  "dropped_samples": 0,
  "queue_depth_samples": 0,
  "timing_source": "aligned" | "proxy",
  "capture_end_ms": 4120.5
}
```

Validation mirrors `PlaybackProgress`: `playback_id` 1–64, `turn_id` optional 1–64, finite enums,
`sample_rate` 8k–96k, non-negative bounded durations/counts, `extra=forbid`; gateway forwards only
when the capability is advertised and the id belongs to the active or recently completed reply (its
known-id window is widened by one with a bounded grace so a genuinely late drain is not lost); at
most one terminal summary per id and ≤1/s per connection; unknown/stale/duplicate ids are dropped and
counted, never reassigned to the next reply. Ownership: everything that arrives at the socket is parsed
and recorded by `stream_deepgram` (through `InternalVoiceIO` on the worker path and `BrowserVoiceIO`
on the local path), so an observation is recorded once; the gateway relays only and records nothing.
Absent summary is recorded as missing data (`voice.playback.summaries{status="missing"}` after a
bounded wait) by that same recorder. That wait runs only for a player-backed transport (the browser,
or the worker hop relaying it); a carrier stream or a legacy client has no summary to report, so it
closes without a wait and records nothing as missing.

Player changes: count underruns (count + duration) on both worklet and buffer paths; record queue
depth at drain; measure the `performance.now()`↔`AudioContext.currentTime` offset at start and set
`timing_source="aligned"` only when a stable offset exists, otherwise `proxy`. Thread `turn_id` from
`audio.started` into `beginReply`. No browser end-of-speech timestamp exists today, so
`capture_end_ms` is optional and the render time is labeled a proxy until a validated local
speech-end reference exists. Keep `playback.progress` and the legacy `playback` ack unchanged.

Carrier: store the final outbound send timestamp with the drain mark; on echo record
`voice.carrier.playback` with `send_to_mark_ms` and `mark_outcome` ∈ {drained, after_clear,
timeout}; separate normal drain from post-clear marks. Endpoint loopback for first audible carrier
latency is a documented procedure, measured separately from browser playback.

### 6. Deployment

- `deploy/otel/collector-config.yaml`: `otlp` receiver (http 4318, grpc 4317), `memory_limiter`,
  `redaction` (allowlist keys), `attributes` (delete known-bad keys), `batch`, `debug`, and
  `otlp/jaeger` exporters with `sending_queue` + `retry_on_failure`; `service.telemetry.metrics` on
  `:8888`, health on `:13133`.
- `docker-compose.observability.yml` with `profiles: ["observability"]`: collector + Jaeger
  all-in-one (pin a version; v2 with a mapped config, or v1 for zero-config — decide at build and
  record the choice). Bind ports to loopback.
- A second opt-in `profiles: ["dashboards"]` layer adds Prometheus + Grafana. Prometheus scrapes the
  Collector's `prometheus` exporter (voice metrics) and the app's `/metrics` (HTTP metrics); Grafana
  loads the dashboard JSON and alert rules. It is independent of the Jaeger profile, so either can
  run alone.
- `ONEONE_OTEL_ENDPOINT` is empty by default; enabling requires setting it and starting the profile.
  The app must never require the Collector.
- Keep the existing `/metrics` scrape. The app's Prometheus file remains request-only; voice metrics
  are **not** duplicated into it. Instead the Collector's **metrics pipeline** exports to a
  `prometheus` (or `prometheusremotewrite`) exporter in the `dashboards` profile, and Prometheus
  scrapes that endpoint, so voice histograms/counters are queryable. The Collector's own
  `service.telemetry.metrics:8888` covers collector-internal health only and is separate. OTel
  dot-names become Prometheus underscore names with unit suffixes; dashboard queries use the
  converted names.
- One log ingestion route: JSON stdout, collected by the deployment's log agent. No `filelog`
  receiver locally; document the file-log option for single-route deployments.
- An API image that runs local audio must be built with `INSTALL_AUDIO=true` so Pipecat (and the
  in-process `LocalAudioPipeline`) is present; `stream_deepgram` spans work regardless. Add build
  args for `build_version`/`build_commit` so resource attributes are useful.

### 7. Sampling and rollout

- Staging: all traces (`parentbased_always_on`). Production: parent-aware probabilistic sampling;
  metrics independent of trace sampling. Tail sampling documented as a later Collector tier only.
- Canary: telemetry disabled vs enabled at equal concurrency, ≥100 ordinary turns per primary
  browser/model config for the p95 sample; p99 exploratory. Separate cold/warm and
  retrieval/tool turns; count timeouts, failures, and missing summaries. Report headless PCM and
  browser render estimates separately from live audible latency.
- Gates: p95 end-of-caller-speech → first audible < 1,200 ms; ≤25 ms additional p95 from telemetry;
  no material increase in underruns, completion failures, or interruption-to-silence.
- Fallback: disable export (endpoint empty) and keep local structured logs.

### 8. Testing

- Unit: provider initialized once; second init is a no-op; allowlist rejects unknown keys; ID
  derivation is stable and opaque; outcome-once under cancellation; malformed `traceparent` falls
  back to a fresh context; Loguru bridge preserves `trace_id`.
- Integration (pytest, in-memory span exporter + fake OTLP HTTP server): failed worker admission
  shows gateway and worker traces; parallel turns stay attributed; late playback callbacks don't
  move to the next id; provider timeout/cancellation/worker loss each record one outcome; sentinel
  transcript/phone/key values absent from logs, spans, and exported batches.
- Resilience: point the exporter at a slow/closed port at the healthy concurrency and assert bounded
  export time, bounded memory/queue, clean shutdown, and audio still flowing.
- Node (`node --test tests/voice-playback.test.mjs tests/audio-client.test.mjs`): underrun
  count/duration, queue depth at drain, clock offset, summary emission only when advertised, no
  summary for stale ids.
- Harnesses: `scripts/replay_voice.mjs` gains a loopback scenario; `scripts/benchmark_voice.py`
  gains OTel correlation output; `scripts/smoke_voice_workers.py` and
  `backend/tests/voice_delivery_benchmark.py` are marked infra-dependent and run where their
  prerequisites exist.
- Collector config validated with the Collector's `validate` command once Docker runs.

### 9. PR sequence and acceptance

| PR | Deliverable | Acceptance |
| --- | --- | --- |
| 1 | `telemetry.py`, `logging_setup.py`, settings, deps/lock, Compose profile + Collector config, redaction tests, admission span + handshake propagation | One provider set per process; failed admission shows both traces + searchable structured error; disabled/unreachable telemetry leaves calls usable |
| 2 | Server stage spans/histograms/counters, Pipecat bridge span, outcome-once, comparable stage names, fault-injection tests | Injected STT/LLM/TTS/relay delay or failure exposes the stage, records one terminal outcome, closes spans; shared-transport stage names match across local/worker/carrier and the ffmpeg fallback emits the three audio stage spans |
| 3 | Browser summary message + player metrics + `turn_id` binding, carrier send-to-mark, replay/loopback tests | Injected post-TTS audio gap shows as delivery failure/underrun; valid interruption correlates to clear/stop; echo doesn't inflate interruptions; reports identify timing source |
| 4 | Dashboard JSON + PromQL, alerts, runbook, dashboards profile, canary procedure | Dashboard covers p50/p95/p99, completion rate, stage latency, summaries received/missing, under/overruns, echo, interruption-to-silence, provider errors, queue pressure; alerts have minimum-traffic guards; runbook has saved-search queries by `session_ref`/`turn_id`/`trace_id` |

## Decisions from the independent builder check

| Raised question | Resolution |
| --- | --- |
| Which event is "end of caller speech", and does the server histogram equal the 1,200 ms gate? | The gate is the client/acoustic measurement (benchmark_voice.py, replay loopback). Server histograms are explicitly labeled proxies; `voice.stt.endpoint`, `voice.stt.utterance_end.delay`, and `voice.turn.provider_eos_to_first_audio` are separate and documented against the endpointing window. `note_speech_end` is not a zero-length boundary. |
| TTS histogram boundary | `voice.tts.first_pcm.duration` starts at a new `tts_request_at` captured at the `Speak` send. The existing `voice tts first audio ms` (measured from turn start) becomes `voice.turn.start_to_first_audio`, not TTS. |
| Metrics transport to the PR 4 dashboard | The Collector's metrics pipeline gets a `prometheus`/`prometheusremotewrite` exporter in the `dashboards` profile; Prometheus scrapes it. App `/metrics` stays request-only. Metrics are not duplicated. |
| JSON logging blast radius | **Decided: root-wide JSON** with exception type only and migrated voice call sites. |
| What `find_spec("pipecat")` gates | Only Pipecat bridge/pipeline spans. `stream_deepgram` stage spans are unconditional (it does not import Pipecat). |
| Who records playback summaries, and does a late summary survive the gateway id window? | `stream_deepgram` records every accepted or missing summary on both paths (`InternalVoiceIO` for the worker hop, `BrowserVoiceIO` locally); the gateway only relays, so nothing is double counted. The gateway known-id window is widened by one with a bounded grace; late summaries attach to the active/recently completed reply and are never reassigned. |
| Admission retries | One parent `voice.gateway.admission` span; one child attempt span per candidate with `attempt`; the admission context is injected on every attempt; terminal session outcome counted once, reconnect attempts counted separately. |

## What is left to the builder

- Exact Grafana/PromQL panel layout, alert thresholds, and the retention policy.
- Whether to wire `CallerSpeechPolicy` into the live path (out of scope here) or count the
  interruption decisions that `deepgram_audio.py` actually makes.
- Jaeger v1 vs v2 for the local profile.
- Whether the deployment enables local audio in the API image (`INSTALL_AUDIO=true`).
- How the deployment's log agent is configured (Compose has none today).
- Canary execution and real audible-latency numbers; these cannot be produced in this environment
  and will be reported as pending, never fabricated.