# Voice Observability Runbook

Operational guide for the voice-observability stack: the OpenTelemetry Collector,
Jaeger (traces), and the optional Prometheus + Grafana `dashboards` profile
(voice metrics). Written for the local verification deployment; adapt hostnames
for a managed backend.

The design is in `docs/superpowers/specs/2026-12-09-voice-observability-design.md`.
Metric names are the OTel -> Prometheus conversions of the spec section 4
contract (`voice.*` -> `voice_*`).

## Enable the stack

Nothing starts on a plain `docker compose up`; the Collector, Jaeger,
Prometheus, and Grafana are all behind Compose profiles.

Full stack (traces **and** dashboards):

```bash
docker compose -f docker-compose.yml -f docker-compose.observability.yml \
  --profile observability --profile dashboards up -d
```

Traces only (Collector + Jaeger):

```bash
docker compose -f docker-compose.yml -f docker-compose.observability.yml \
  --profile observability up -d
```

Dashboards only (Collector metrics + Prometheus + Grafana):

```bash
docker compose -f docker-compose.yml -f docker-compose.observability.yml \
  --profile dashboards up -d
```

> Dashboards alone still work because `otel-collector` belongs to both profiles.
> With the `observability` profile down, the Collector's Jaeger trace exporter
> retries and drops spans; that is bounded and non-fatal. **Voice panels fill
> only when the shared collector is up** — always include it (it is automatic
> above).

Loopback URLs (all ports bind to `127.0.0.1`):

| Service | URL |
| --- | --- |
| Grafana | http://127.0.0.1:3001 |
| Prometheus | http://127.0.0.1:9090 |
| Jaeger UI | http://127.0.0.1:16686 |
| Collector internal metrics (host) | http://127.0.0.1:8888/metrics |
| Collector internal metrics (in-network) | http://otel-collector:8888/metrics |
| Collector voice-metrics (Prometheus exporter) | http://127.0.0.1:8889/metrics |

The Grafana dashboard UID is `voice-observability` (folder **Voice
Observability**). Set `GRAFANA_ADMIN_PASSWORD` before starting the `dashboards`
profile; it is required and the profile fails closed when unset.

## Saved searches by session_ref / turn_id / trace_id

The join key is `(session_ref, turn_id, playback_id)`. `session_ref`, `turn_id`,
and `playback_id` are **never metric labels** — Prometheus cannot group by them.
Use logs and traces to find a turn, then metrics to see the shape around it.

### Search by `session_ref`

`session_ref` is an opaque, stable HMAC of the session id (same value in every
process that holds `ONEONE_SECRET_KEY`).

- JSON log query (deployment log agent, e.g. Loki/Grafana or a shell `jq`):
  `{service="oneone-api"} | json | session_ref="<ref>"`
- Jaeger UI: Search -> Tags -> `session_ref=<ref>`.
- The value is derived deterministically, so the same call can be found again
  later without ever exposing the raw session id.

### Search by `turn_id`

`turn_id` is the existing per-session id (`t1`, `t2`, ...; the greeting is
`greeting`).

- JSON log query: `{service="oneone-api"} | json | session_ref="<ref>" | turn_id="t3"`
- Jaeger UI: Search -> Tags -> `turn_id=t3` (optionally with `session_ref`).

### Search by `trace_id`

`trace_id` is the W3C trace id (32 hex chars) present in every structured log
line and every span.

- Jaeger UI: open http://127.0.0.1:16686/trace/<32-hex-trace-id> directly.
- JSON log filter: `{service="oneone-api"} | json | trace_id="<32-hex>"`.
- A failed worker admission shows a gateway **admission** span and a worker
  **session** span sharing the same `trace_id`.

## Browser Voice disconnects

Look for `Speech session failed:` in the process running the Deepgram session:
`backend` for inline Browser Voice, or the serving voice worker for worker-backed
sessions. The warning includes the first observed failure's `stage` and
`category`. For example, `stage=greeting.flush category=socket_closed` points to
the outbound synthesis flush after readiness, while `stage=browser.pcm
category=invalid_data` points to microphone frame validation, not Deepgram.

Other stages distinguish browser receive/control, provider DNS
(`provider.resolve`), recognition (`stt.*`), synthesis (`tts.*`), and
unclassified session failures (`session`). An optional
`provider_close_code` is the received upstream close number, not the close code
shown in the browser. The warning does not include provider reason strings,
credentials, URLs, transcripts, or audio. A normal End does not emit it.

## Alerts and response

Alert rules live in `deploy/dashboards/prometheus/voice-alerts.yml` (group
`voice`). Every traffic-sensitive rule is guarded by
`sum(rate(voice_turn_attempts_total[10m])) >= 0.1` so a single quiet turn cannot
fire it.

| Alert | Severity | First checks |
| --- | --- | --- |
| `VoiceTurnLatencyHigh` | warning | Server **proxy** p95 (provider EOS -> first audio) > 1.2 s. Check STT endpointing, `voice_llm_first_delta_duration_seconds`, `voice_tts_first_pcm_duration_seconds`. Remember this is not the 1,200 ms acoustic gate. |
| `VoiceCompletionRateDrop` | critical | Completions/attempts < 0.9. Look at `voice_turn_cancellations_total`, `voice_turn_timeouts_total`, `voice_turn_failures_total`, and `voice_provider_errors_total`. |
| `VoicePlaybackProblemsRising` | warning | Underruns rising. Check the browser summaries panel for `status=missing`/drained, queue pressure, and relay reconnects. |
| `VoiceWorkerSaturation` | critical | `voice_worker_active`/`voice_worker_capacity` > 0.9. Scale workers or shed load; admissions may fail next. |
| `VoiceTelemetryDropped` | warning | Collector export failures. Check `otelcol_exporter_queue_size` and Prometheus/Jaeger reachability. Panels and alerts may be under-reporting. |

## Disable telemetry

Telemetry must never make a call worse. To turn export off without stopping the
stack, clear the endpoint so the app emits no OTLP traffic:

```bash
# in .env (or the service environment)
ONEONE_OTEL_ENDPOINT=
```

An empty `ONEONE_OTEL_ENDPOINT=` disables export entirely; structured JSON logs
to stdout continue. To stop the containers:

```bash
docker compose -f docker-compose.yml -f docker-compose.observability.yml \
  --profile observability --profile dashboards down
```

## Log route

There is exactly **one** log ingestion route: **structured JSON on stdout**,
collected by the deployment's log agent. The Collector has **no `filelog`
receiver and no logs pipeline**.

For a single-route deployment that reads files, the file-log option is the
Collector `filelog` receiver plus a `logs` pipeline — documented here, **not
enabled** in this config, to keep one route and avoid double ingestion.

## The app `/metrics` scrape and ONEONE_METRICS_TOKEN

Prometheus scrapes the API's request-only `/metrics` (job `oneone-app`, target
`backend:8000`). The app's `/metrics` never carries voice metrics; voice data
comes only from the Collector exporter (`voice-collector`, `otel-collector:8889`).

When `ONEONE_METRICS_TOKEN` is set, the app requires
`Authorization: Bearer <token>` and an unauthenticated scrape returns 401, which
silently leaves the HTTP panels blank. Two options:

1. Leave `ONEONE_METRICS_TOKEN` empty (default: unauthenticated) on a private
   network.
2. Supply a token file to Prometheus. In
   `deploy/dashboards/prometheus/prometheus.yml`, under the `oneone-app` job:

   ```yaml
   authorization:
     type: Bearer
     credentials_file: /etc/prometheus/metrics-token
   ```

   and mount the file read-only into the `prometheus` service. Never hardcode
   the token in the scrape config.

## Troubleshooting

- **Voice panels empty, HTTP panels fine:** the Collector is not running (run
  the combined profile above) or the scrape of `otel-collector:8889` is failing.
- **HTTP panels empty, voice panels fine:** `ONEONE_METRICS_TOKEN` is set but the
  scrape has no token file (see above).
- **No traces in Jaeger:** confirm the `observability` profile is up and
  `ONEONE_OTEL_ENDPOINT` points at `http://otel-collector:4318`.
- **`otelcol_*` names missing:** Collector-internal metric names are
  version-dependent; confirm against a live scrape of the collector's internal
  telemetry. From the host that is `http://127.0.0.1:8888/metrics`; from another
  Compose container (for example the Prometheus container) it is
  `http://otel-collector:8888/metrics`. The exporter binds `0.0.0.0:8888` so the
  in-network URL is reachable.
