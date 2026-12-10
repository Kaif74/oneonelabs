# Voice Observability PR 4 — Canary Gate Report

Status: **template**. Live canary numbers **cannot be produced in this
environment** (Docker daemon stopped, no live provider/carrier calls), so every
gate value below stays `pending`. Do not fabricate figures. Fill this in by
running `docs/VOICE_OBSERVABILITY_CANARY.md` against a real deployment.

- Revision under test: pending
- Build version / commit: pending
- Primary browser/model config(s): pending
- Turns per arm (ordinary, per config): pending (target >= 100 for p95)
- Date / operator: pending

## Gates (disabled arm vs enabled arm)

All arm values are `pending` until a live canary is run. "Disabled" = export off
(`ONEONE_OTEL_ENDPOINT=`); "Enabled" = export on. The end-to-end gate is the
client/acoustic measurement, not a server histogram.

| Gate | Target | Disabled arm | Enabled arm | Delta (enabled - disabled) |
| --- | --- | --- | --- | --- |
| End-of-caller-speech -> first audible **p95** | < 1,200 ms | pending | pending | pending |
| Telemetry overhead (**p95** delta) | <= **25 ms** | n/a | n/a | pending |
| Playback **underrun** rate | no material increase | pending | pending | pending |
| Turn **completion** rate | no material decrease | pending | pending | pending |
| Interruption-to-silence (`voice_interruptions_total{decision}`) | no material increase | pending | pending | pending |
| Timeouts / failures / missing summaries | no material increase | pending | pending | pending |

### p99 (exploratory)

| Gate | Disabled arm | Enabled arm |
| --- | --- | --- |
| End-of-caller-speech -> first audible p99 (exploratory) | pending | pending |

## Measurement buckets (do not mix)

| Bucket | Disabled arm | Enabled arm |
| --- | --- | --- |
| Headless PCM estimate (`benchmark_voice.py`) | pending | pending |
| Browser render estimate (replay loopback) | pending | pending |
| Live audible latency (real browser/carrier) | pending | pending |

## Environment note

Live canary numbers cannot be produced in this environment. Docker is stopped and
no live voice provider or carrier is reachable, so the arms above are `pending`.
This report is a runnable procedure plus an evidence table, not a claim of
results.

## PR 4 verification evidence

Recorded in Task 10. Each row is a literal result taken from a command actually
run in this environment.

| Check | Command | Result |
| --- | --- | --- |
| PR 4 structural suite | `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q` | pending |
| PR 1 deployment regression | `.venv\Scripts\python.exe -m pytest tests/test_deployment_observability_config.py tests/test_telemetry.py -q` | pending |
| Compose config (both profiles) | `docker compose ... --profile observability --profile dashboards config` | pending |
| Compose config (dashboards only) | `docker compose ... --profile dashboards config` | pending |
| `promtool check rules` | `promtool check rules deploy/dashboards/prometheus/voice-alerts.yml` | pending |
| Live scrape of `otelcol_*` names | scrape `otel-collector:8888` and confirm names | pending |
| Grafana/Prometheus image tags exist | pull `grafana/grafana:11.3.0`, `prom/prometheus:v2.55.0` | pending |
