# Voice observability program plan

Spec: `docs/superpowers/specs/2026-12-09-voice-observability-design.md`

This program ships as four reviewable PRs. Each PR is one plan file and produces working, testable
software on its own. PR 2–4 depend on the interfaces frozen in PR 1; later plan files are authored
against this index and the spec just before their execution, so no plan guesses at code that does
not exist yet.

| PR | Plan file | Depends on |
| --- | --- | --- |
| 1 | `2026-12-09-voice-observability-pr1.md` | — |
| 2 | `2026-12-09-voice-observability-pr2.md` (authored before PR 2) | PR 1 |
| 3 | `2026-12-09-voice-observability-pr3.md` (authored before PR 3) | PR 1 IDs; starts in parallel with PR 2 |
| 4 | `2026-12-09-voice-observability-pr4.md` (authored before PR 4) | PR 1–3 metric contract |

## Frozen interfaces (PR 1 produces these; do not rename)

`backend/app/telemetry.py`

```python
ALLOWED_ATTRIBUTES: frozenset[str]
FORBIDDEN_ATTRIBUTES: frozenset[str]

def configure_telemetry(
    *, service_name: str, environment: str, version: str, instance_id: str,
    settings: Settings, span_exporter: SpanExporter | None = None,
    metric_reader: MetricReader | None = None,
) -> bool: ...

def shutdown_telemetry(*, timeout_seconds: float = 5.0) -> None: ...
def reset_telemetry_for_tests() -> None: ...
def get_tracer(name: str = "oneone") -> Tracer: ...
def get_meter(name: str = "oneone") -> Meter: ...
def session_ref(session_id: str) -> str: ...
def allowed_attributes(**fields: object) -> dict[str, object]: ...
def span(name: str, *, context: Context | None = None,
         links: Sequence[Link] | None = None, **attributes: object) -> ContextManager[Span]: ...
def inject_trace_headers(headers: dict[str, str], *,
                         context: Context | None = None) -> dict[str, str]: ...
def extract_trace_context(headers: Mapping[str, str]) -> Context: ...
def log_event(event: str, *, severity: str = "INFO", **fields: object) -> None: ...
```

`backend/app/logging_setup.py`

```python
def configure_logging(*, service_name: str, level: str, environment: str,
                      version: str, stream: TextIO | None = None) -> None: ...
class JsonFormatter(logging.Formatter): ...
class LoguruBridge:  # callable Loguru sink, re-enters stdlib logging
    def __call__(self, message: object) -> None: ...
def sanitize_message(text: str) -> str: ...
```

`backend/app/core/config.py` settings (env prefix `ONEONE_`): `otel_endpoint` (`""` disables
export), `otel_service_name`, `otel_auth_token`, `otel_traces_sampler`
(`parentbased_always_on`), `otel_export_timeout_seconds` (5), `otel_trace_schedule_delay_ms`
(5000), `otel_metric_interval_seconds` (30), `otel_console_export` (false),
`voice_playback_summary_sample_rate` (1.0).

## ID and naming contract

- `session_ref = base64url(HMAC-SHA256(key, "session:" + session_id))[:22]`, key =
  `ONEONE_SECRET_KEY` → `voice_worker_secret` → unkeyed SHA-256 fallback. Stable across processes,
  opaque in output, never a metric label.
- `turn_id` = existing `t{n}` / `greeting`; `playback_id` = existing uuid4. Join key is
  `(session_ref, turn_id, playback_id)`.
- Span names: `voice.gateway.admission`, `voice.gateway.admission.attempt`,
  `voice.worker.admission`, `voice.worker.session`, `voice.turn`, `voice.stt`, `voice.llm`,
  `voice.tts`, `voice.media.send`, `voice.pipecat.bridge`, `voice.playback`, `voice.carrier.playback`.
- Log events: `voice.session.admitted`, `voice.session.closed`, `voice.turn.started`,
  `voice.turn.completed`, `voice.turn.cancelled`, `voice.turn.timeout`, `voice.turn.failed`,
  `voice.stage.failed`, `voice.playback.summary`, `voice.worker.drained`,
  `voice.telemetry.disabled`.

## PR outlines (not yet planned)

- **PR 2:** `stream_deepgram` stage spans/histograms/counters; Pipecat bridge span;
  `voice.turn` per-turn root trace with link; outcome-once; `tts_request_at`; `provider_eos` proxies;
  comparable names across local/worker/carrier; fault-injection tests.
- **PR 3:** `playback.summary` capability + strict message; player underrun/queue/clock-offset and
  `turn_id` binding; carrier send-to-mark; replay loopback; Node tests.
- **PR 4:** Collector `prometheus` exporter, Prometheus + Grafana `dashboards` profile, dashboard
  JSON, alert rules, runbook, canary procedure and gate report (live numbers marked pending).