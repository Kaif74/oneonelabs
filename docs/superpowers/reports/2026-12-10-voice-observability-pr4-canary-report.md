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
| PR 4 structural suite | `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q` | **passed** (15 passed) |
| PR 1 deployment regression | `.venv\Scripts\python.exe -m pytest tests/test_deployment_observability_config.py tests/test_telemetry.py -q` | **passed** (13 passed) |
| Compose config (both profiles) | `docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile observability --profile dashboards config` | **passed** (exit 0) |
| Compose config (dashboards only) | `docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile dashboards config` | **passed** (exit 0) |
| `promtool check rules` | `promtool check rules deploy/dashboards/prometheus/voice-alerts.yml` | pending — `promtool` is not installed in this environment |
| Live scrape of `otelcol_*` names | scrape `otel-collector:8888` and confirm names | pending — Docker daemon stopped |
| Grafana/Prometheus image tags exist | `docker pull grafana/grafana:11.3.0`, `docker pull prom/prometheus:v2.55.0` | pending — Docker daemon stopped |

Notes:
- The two `docker compose config` checks required dummy values for the base
  compose's required variables (`ONEONE_APP_DB_PASSWORD`, `ONEONE_SECRET_KEY`,
  `ONEONE_VOICE_WORKER_SECRET`, `GRAFANA_ADMIN_PASSWORD`) because no `.env`
  exists in the tree; interpolation and merge validated cleanly (exit 0).
- `promtool` and image-tag confirmation remain pending; they must be run where
  those tools/daemon exist.

