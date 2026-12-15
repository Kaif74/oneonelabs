# Voice Observability Canary Procedure

A repeatable comparison of the voice pipeline **without** telemetry export
(disabled arm) versus **with** telemetry export (enabled arm), used to prove that
observability does not make a call worse and that the release gate still holds.

The live numbers are produced by running this procedure against a real
deployment. They **cannot be produced in this environment** (Docker daemon
stopped, no live provider calls); the accompanying gate report ships as a
template whose values stay `pending`. Do not fabricate figures.

Spec: `docs/superpowers/specs/2026-12-09-voice-observability-design.md` sections
5 and 7. Runbook: `docs/VOICE_OBSERVABILITY_RUNBOOK.md`.

## Gates

| Gate | Target | How it is measured |
| --- | --- | --- |
| End-of-caller-speech -> first audible | p95 **< 1,200 ms** | Client/acoustic harness only (`benchmark_voice.py`, replay loopback). Never the server histogram. |
| Telemetry overhead | **<= 25 ms** additional p95 vs the disabled arm | Same harness, enabled arm minus disabled arm. |
| Playback underruns | no material increase | Browser `playback.summary` underrun counts (enabled vs disabled). |
| Completion failures | no material increase | `voice.turn.failures` / timeouts / cancellations. |
| Interruption-to-silence | no material increase | Compare p95 milliseconds from caller interruption onset to the last audible assistant sample. |

## Method

Run both arms **at equal concurrency**, changing only telemetry:

- **Disabled arm:** `ONEONE_OTEL_ENDPOINT=` (empty; export off, JSON logs on).
- **Enabled arm:** `ONEONE_OTEL_ENDPOINT=http://otel-collector:4318` with the
  `observability` profile up (and `dashboards` if you want live panels).

For each arm, set the endpoint in `.env`, then use the runbook's
[recreation command](VOICE_OBSERVABILITY_RUNBOOK.md#disable-telemetry) for
the API and both workers. Verify all three values with `printenv` before
sampling. Keep the Collector running across arms.

Replay matching interruptions during assistant speech in both arms. Timestamp
caller onset and assistant output on the same client clock or synchronized
acoustic channels. Record missed stops separately. Keep the gate pending if
either arm lacks timing data. Decision counts alone cannot measure latency.

Per arm, collect:

- **>= 100 ordinary turns** per primary browser/model config for the p95 sample.
  Report p99 as **exploratory** only (too few samples to gate on).
- **Cold and warm** turns counted separately.
- **Retrieval/tool** turns counted separately from plain turns.
- Count **timeouts, failures, and missing playback summaries**
  (`voice.playback.summaries{status="missing"}`).

Report the numbers in distinct buckets and never mix them:

- **Headless PCM estimate** (server-side, no browser).
- **Browser render estimate** (replay harness, simulated clock).
- **Live audible latency** (real browser/carrier, the only true gate source).

## Scripts and their infra needs

| Script | Role | Infrastructure requirements |
| --- | --- | --- |
| `scripts/benchmark_voice.py` | Replays a single-utterance mono 16 kHz WAV through the deployed audio endpoint for the headless PCM figure; `--replay` drives the offline Node harness for the browser render estimate. | A deployed voice endpoint, provider keys, and a mono 16 kHz WAV. `--replay` additionally needs Node.js. |
| `scripts/smoke_voice_workers.py` | Exercises worker admission/ownership against disposable services. **Infra-dependent.** | `docker-compose.test.yml` services, a migrated database, and `oneone-voice-review:local` built with `INSTALL_AUDIO=true`. |
| `scripts/replay_voice.mjs` | Offline, deterministic playback replay. **No network.** | Node.js only. |

`smoke_voice_workers.py` is **infra-dependent** and only runs where its
prerequisites exist; record it as pending otherwise.

## Procedure

1. Deploy the target revision immutable; record the build version/commit.
2. Confirm the **disabled arm**: `ONEONE_OTEL_ENDPOINT=`; start services.
3. Drive >= 100 ordinary turns per primary config via `benchmark_voice.py`
   (headless) and the browser/replay loop; capture p50/p95/p99, completion,
   underruns, timeouts, failures, missing summaries. Keep cold/warm and
   retrieval/tool split.
4. Recreate services with `ONEONE_OTEL_ENDPOINT` set and the Collector up; repeat step 3
   identically (same concurrency, same scripts, same WAVs).
5. Compute deltas (enabled - disabled) for each gate and fill the gate report.
6. If telemetry is implicated in a regression, **fall back**: clear
   `ONEONE_OTEL_ENDPOINT=` to disable export and keep local structured logs, then
   investigate with traces only around the offending `trace_id`.

## Fallback

Repeat the disabled arm's endpoint change, service recreation and verification
from the [runbook](VOICE_OBSERVABILITY_RUNBOOK.md#disable-telemetry).

Structured JSON logs to stdout continue, so a failed turn is still findable by
`session_ref` / `turn_id` / `trace_id` (see the runbook).
