# Voice Observability PR 4 — Dashboard, Alerts, Runbook, and Canary Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the voice-observability verification layer: a Collector metrics pipeline that redacts and exposes voice metrics, an opt-in `dashboards` Compose profile (Prometheus + Grafana), dashboard JSON + PromQL, minimum-traffic alert rules, a runbook with saved searches by `session_ref`/`turn_id`/`trace_id`, and a canary procedure with a gate report whose live numbers are marked pending.

**Architecture:** The app already emits OTLP metrics to the Collector's `otlp` receiver (PR 1 providers; PR 2/3 instruments per the spec §4 contract). PR 4 adds `redaction` to the Collector **metrics** pipeline so no disallowed key leaves the process, keeps the `prometheus` exporter at `:8889`, and adds a separate opt-in `dashboards` profile where Prometheus scrapes that exporter plus the app's request-only `/metrics`. Grafana provisions the Prometheus datasource and loads one dashboard JSON; alert rules live in a Prometheus rule file with minimum-traffic guards. The runbook and canary procedure are plain docs; the gate report is a template whose live values stay `pending` because Docker and live calls are unavailable here.

**Tech Stack:** OpenTelemetry Collector contrib `0.166.0`, Prometheus `v2.55.0` (pinned), Grafana `11.3.0` (pinned), Docker Compose profiles, PromQL, Grafana dashboard JSON (schema v39+), PyYAML + pytest structural tests, `promtool`/`docker compose config` for manual validation (may be absent/stopped).

**Spec:** `docs/superpowers/specs/2026-12-09-voice-observability-design.md`

**Depends on:** PR 1 frozen interfaces (`backend/app/telemetry.py`, `logging_setup.py`) and the spec §4 metric contract. The PR 2 and PR 3 plan files do not exist yet in this tree; this plan is authored against the **spec §4 instrument names** and requires PR 2/PR 3 to emit exactly those names. Where a name is not yet fixed by the spec, it is called out in "Unresolved ambiguities" and in the contract test that owns it.

## Global Constraints

- Single log ingestion route: JSON on stdout only. The Collector has **no** `filelog` receiver and **no** `logs` pipeline; document the file-log option instead of adding it.
- Metrics are **independent of trace sampling**: the metrics pipeline contains no sampler processor, and no task may gate a metric reader on `otel_traces_sampler`.
- Voice metrics are **never duplicated** into the app's request-only `/metrics` (`backend/app/observability.py` stays request-only); the Collector metrics pipeline is the only voice-metric path.
- OTel dotted instrument names are converted to Prometheus underscore names with unit suffixes; dashboard and alert queries use the converted names (mapping pinned in Task 6).
- Low-cardinality labels only: `channel`, `execution_mode`, `outcome`, `provider`, `stage`, `reason`, `codec`, `status`, `decision`. `session_ref`, `turn_id`, `playback_id`, `voice`, model names are **not** metric labels and must never appear in a `by (...)` clause.
- All ports bind to `127.0.0.1` (loopback). No hardcoded secrets; the Grafana admin password comes from `GRAFANA_ADMIN_PASSWORD` and fails closed when unset.
- Windows/PowerShell. Run pytest from `backend` as `.venv\Scripts\python.exe -m pytest tests/<file> -q`. Watch step commands run from the repo root.
- Docker daemon may be stopped and `promtool` may be absent: record `docker compose config` / `promtool check rules` / live-scrape checks as **pending**, never as passed.
- Live canary numbers cannot be produced in this environment; the gate report ships as a template with `pending` values and no fabricated figures.
- Do not modify application code or `backend/app/telemetry.py`.

## Review Focus

- A token-protected `ONEONE_METRICS_TOKEN` breaks the app scrape: the runbook must show how to supply a token file, or the HTTP panels are silently blank. (Tasks 2, 8)
- The Collector `prometheus` exporter normalization differs from the dashboard's assumed names: panels stay empty while looking healthy. The contract test pins the mapping and Task 10 records the live-scrape confirmation as pending. (Tasks 5, 6, 10)
- Running `--profile dashboards` alone leaves voice panels empty: the Collector must belong to both profiles, and the runbook must state the combined command. (Tasks 7, 8)
- Adding `redaction` to the metrics pipeline can strip resource keys the alerts group by (`service.name`): the allowlist must keep needed keys and the test asserts a query still resolves. (Tasks 1, 6)
- Grafana's host port collides with an existing `:3000` service or ships a default password: map Grafana to loopback `:3001` and source the password from env. (Tasks 7, 9)
- `promtool`/`docker` missing at execution: the plan must degrade to "pending", not to a false green. (Tasks 3, 7, 10)

## File structure

- `deploy/otel/collector-config.yaml` — add `redaction` (and `attributes`) to the **metrics** pipeline; keeps the `prometheus` exporter and single log route. (Task 1)
- `deploy/dashboards/prometheus/prometheus.yml` — scrape jobs for the Collector metrics exporter, the Collector internal metrics, and the app `/metrics`; points at the rule file. (Task 2)
- `deploy/dashboards/prometheus/voice-alerts.yml` — Prometheus alert rules with minimum-traffic guards. (Task 3)
- `deploy/dashboards/grafana/provisioning/datasources/prometheus.yml` — default Prometheus datasource. (Task 4)
- `deploy/dashboards/grafana/provisioning/dashboards/dashboards.yml` — dashboard provider file path. (Task 4)
- `deploy/dashboards/grafana/dashboards/voice-observability.json` — the one dashboard: turn percentiles, completion rate/samples, stage latency, browser reports, under/overruns, echo, interruption-to-silence, provider errors, worker queue pressure, with `channel`/`execution_mode` filters. (Task 5)
- `docker-compose.observability.yml` — add the `dashboards` profile (`prometheus`, `grafana`) and put the shared collector in both profiles. (Task 7)
- `docs/VOICE_OBSERVABILITY_RUNBOOK.md` — operational runbook with saved searches. (Task 8)
- `docs/VOICE_OBSERVABILITY_CANARY.md` — canary procedure reuse of the three scripts. (Task 9)
- `docs/superpowers/reports/2026-12-10-voice-observability-pr4-canary-report.md` — gate report template, live values pending. (Task 9)
- `.env.example` — dashboards profile variables (Grafana password, retention, metric token note). (Task 9/10)
- `backend/tests/test_voice_observability_dashboards.py` — all PR 4 structural tests. (Tasks 1–9)

---

### Task 1: Add redaction to the Collector metrics pipeline

**Files:**
- Modify: `deploy/otel/collector-config.yaml` (`service.pipelines.metrics`)
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the existing `memory_limiter`, `attributes`, `redaction`, `batch` processors, the `prometheus` exporter (`0.0.0.0:8889`).
- Produces: a metrics pipeline `receivers: [otlp]`, `processors: [memory_limiter, attributes, redaction, batch]`, `exporters: [prometheus, debug]`; no `filelog` receiver and no `logs` pipeline.

- [ ] **Step 1: Write the failing test**

```python
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _collector():
    return yaml.safe_load((ROOT / "deploy/otel/collector-config.yaml").read_text())


def test_metrics_pipeline_redacts_and_ignores_sampling():
    metrics = _collector()["service"]["pipelines"]["metrics"]
    assert metrics["processors"] == ["memory_limiter", "attributes", "redaction", "batch"]
    assert metrics["exporters"] == ["prometheus", "debug"]
    for sampler in ("probabilistic_sampler", "tail_sampling"):
        assert sampler not in metrics["processors"]


def test_single_log_ingestion_route():
    config = _collector()
    assert "filelog" not in config["receivers"]
    assert "logs" not in config["service"]["pipelines"]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL — current metrics pipeline is `[memory_limiter, batch]`.

- [ ] **Step 3: Add `attributes` and `redaction` to the metrics pipeline**

In `deploy/otel/collector-config.yaml`, change `service.pipelines.metrics.processors` to `[memory_limiter, attributes, redaction, batch]` and add a comment that voice metrics share the span-attribute allowlist, that metrics are not sampled, and that there is one log route (JSON stdout). Leave the `prometheus` exporter and the `health_check` extension unchanged.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add deploy/otel/collector-config.yaml backend/tests/test_voice_observability_dashboards.py
git commit -m "feat: redact the collector metrics pipeline"
```

---

### Task 2: Add the Prometheus scrape configuration

**Files:**
- Create: `deploy/dashboards/prometheus/prometheus.yml`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the Collector `prometheus` exporter (`otel-collector:8889`), the Collector internal metrics (`otel-collector:8888`), the app `/metrics` (`backend:8000/metrics`).
- Produces: three scrape jobs (`voice-collector`, `otel-collector-internal`, `oneone-app`) and `rule_files: ["/etc/prometheus/voice-alerts.yml"]`.

- [ ] **Step 1: Write the failing test**

```python
def _prometheus():
    return yaml.safe_load((ROOT / "deploy/dashboards/prometheus/prometheus.yml").read_text())


def test_prometheus_scrapes_voice_app_and_collector():
    config = _prometheus()
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    assert "otel-collector:8889" in str(jobs["voice-collector"]["static_configs"])
    assert "otel-collector:8888" in str(jobs["otel-collector-internal"]["static_configs"])
    app = jobs["oneone-app"]
    assert "backend:8000" in str(app["static_configs"])
    assert app["metrics_path"] == "/metrics"
    assert config["rule_files"] == ["/etc/prometheus/voice-alerts.yml"]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `FileNotFoundError: deploy/dashboards/prometheus/prometheus.yml`.

- [ ] **Step 3: Write the scrape config**

Create `deploy/dashboards/prometheus/prometheus.yml` with `global.scrape_interval: 15s`, the three jobs above, and `rule_files`. On the `oneone-app` job, add a comment that when `ONEONE_METRICS_TOKEN` is set the operator must supply `authorization.credentials_file` (or unset the token); do not hardcode a token. Set `--storage.tsdb.retention.time=15d` in the Compose command (Task 7), not here.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add deploy/dashboards/prometheus/prometheus.yml backend/tests/test_voice_observability_dashboards.py
git commit -m "feat: add prometheus scrape config for voice and app metrics"
```

---

### Task 3: Add alert rules with minimum-traffic guards

**Files:**
- Create: `deploy/dashboards/prometheus/voice-alerts.yml`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the Prometheus metric names produced by Task 6's mapping.
- Produces: one rule group `voice` with alerts `VoiceTurnLatencyHigh`, `VoiceCompletionRateDrop`, `VoicePlaybackProblemsRising`, `VoiceWorkerSaturation`, `VoiceTelemetryDropped`; every rule has `for`, `labels.severity`, `annotations.summary`, and an `expr`.

- [ ] **Step 1: Write the failing test**

```python
def _alerts():
    return yaml.safe_load((ROOT / "deploy/dashboards/prometheus/voice-alerts.yml").read_text())


def _rules():
    return {rule["alert"]: rule for group in _alerts()["groups"] for rule in group["rules"]}


def test_alert_rules_have_guards_and_metadata():
    rules = _rules()
    expected = {
        "VoiceTurnLatencyHigh",
        "VoiceCompletionRateDrop",
        "VoicePlaybackProblemsRising",
        "VoiceWorkerSaturation",
        "VoiceTelemetryDropped",
    }
    assert set(rules) == expected
    for rule in rules.values():
        assert rule["for"]
        assert rule["labels"]["severity"] in {"warning", "critical"}
        assert rule["annotations"]["summary"]
        assert rule["expr"]


def test_traffic_sensitive_alerts_require_minimum_traffic():
    rules = _rules()
    for name in ("VoiceTurnLatencyHigh", "VoiceCompletionRateDrop", "VoicePlaybackProblemsRising"):
        assert "voice_turn_attempts_total" in rules[name]["expr"]
    assert "voice_worker_active" in rules["VoiceWorkerSaturation"]["expr"]
    assert "otelcol_exporter" in rules["VoiceTelemetryDropped"]["expr"]
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `FileNotFoundError: deploy/dashboards/prometheus/voice-alerts.yml`.

- [ ] **Step 3: Write the rules with explicit minimum-traffic guards**

Create `deploy/dashboards/prometheus/voice-alerts.yml`. Every traffic-sensitive expression ANDs a guard of the form `and sum(rate(voice_turn_attempts_total[10m])) >= 0.1` (≈60 turns/10m: the rate is per-second, so 0.1/s × 600 s); define the threshold once as a `# minimum traffic` comment. Use these exprs:

- `VoiceTurnLatencyHigh`: `histogram_quantile(0.95, sum(rate(voice_turn_provider_eos_to_first_audio_duration_seconds_bucket[5m])) by (le)) > 1.2` guarded as above, `for: 10m`, `severity: warning`.
- `VoiceCompletionRateDrop`: `sum(rate(voice_turn_completions_total[10m])) / clamp_min(sum(rate(voice_turn_attempts_total[10m])), 1) < 0.9` guarded, `for: 10m`, `severity: critical`.
- `VoicePlaybackProblemsRising`: `sum(rate(voice_playback_underruns_total[5m])) > 0.5` guarded, `for: 10m`, `severity: warning`.
- `VoiceWorkerSaturation`: `max(sum(voice_worker_active) / clamp_min(sum(voice_worker_capacity), 1)) > 0.9` for `10m`, `severity: critical` (guard on `voice_worker_capacity > 0`).
- `VoiceTelemetryDropped`: `sum(rate(otelcol_exporter_send_failed_metric_points_total[5m])) > 0` for `5m`, `severity: warning`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add deploy/dashboards/prometheus/voice-alerts.yml backend/tests/test_voice_observability_dashboards.py
git commit -m "feat: add voice alert rules with minimum-traffic guards"
```

---

### Task 4: Add Grafana datasource and dashboard provisioning

**Files:**
- Create: `deploy/dashboards/grafana/provisioning/datasources/prometheus.yml`
- Create: `deploy/dashboards/grafana/provisioning/dashboards/dashboards.yml`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the `prometheus` Compose service URL `http://prometheus:9090`.
- Produces: a default Prometheus datasource named `Prometheus` and a provider that loads `/var/lib/grafana/dashboards`.

- [ ] **Step 1: Write the failing test**

```python
def test_grafana_provisioning_uses_prometheus_and_folder():
    ds = yaml.safe_load(
        (ROOT / "deploy/dashboards/grafana/provisioning/datasources/prometheus.yml").read_text()
    )["datasources"]
    assert ds[0]["type"] == "prometheus"
    assert ds[0]["url"] == "http://prometheus:9090"
    assert ds[0]["isDefault"] is True
    provider = yaml.safe_load(
        (ROOT / "deploy/dashboards/grafana/provisioning/dashboards/dashboards.yml").read_text()
    )["providers"]
    assert provider[0]["options"]["path"] == "/var/lib/grafana/dashboards"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `FileNotFoundError` for the datasource file.

- [ ] **Step 3: Write the two provisioning files**

Create the datasource file (`apiVersion: 1`, one `prometheus` datasource, `access: proxy`, `isDefault: true`, `editable: false`) and the provider file (`apiVersion: 1`, `providers` with `folder: Voice Observability`, `path: /var/lib/grafana/dashboards`, `disableDeletion: true`).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add deploy/dashboards/grafana/provisioning backend/tests/test_voice_observability_dashboards.py
git commit -m "feat: provision the grafana prometheus datasource and dashboard folder"
```

---

### Task 5: Write the voice-observability dashboard JSON

**Files:**
- Create: `deploy/dashboards/grafana/dashboards/voice-observability.json`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the Prometheus names from Task 6's mapping and Grafana template variables.
- Produces: one dashboard with `templating.list` variables `channel` (static: `All`, `browser`, `worker_preview`, `carrier`) and `execution_mode` (static: `All`, `local`, `worker`), and a panel set whose titles cover every acceptance item.

- [ ] **Step 1: Write the failing test**

```python
import json


def _dashboard():
    return json.loads(
        (ROOT / "deploy/dashboards/grafana/dashboards/voice-observability.json").read_text()
    )


def test_dashboard_has_filters_and_required_panels():
    dash = _dashboard()
    variables = {item["name"]: item for item in dash["templating"]["list"]}
    assert set(variables) >= {"channel", "execution_mode"}
    assert "carrier" in variables["channel"]["query"]
    assert "worker" in variables["execution_mode"]["query"]
    titles = " ".join(panel["title"].lower() for panel in dash["panels"])
    for required in (
        "p50", "p95", "p99", "completion", "sample", "stage latency",
        "browser", "underrun", "overrun", "echo", "interruption",
        "provider error", "queue pressure", "local vs worker",
    ):
        assert required in titles, required
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `FileNotFoundError` for the dashboard JSON.

- [ ] **Step 3: Write the dashboard**

Create `deploy/dashboards/grafana/dashboards/voice-observability.json` (schema v39, `uid: voice-observability`) with the two template variables and panels:

- Turn latency p50/p95/p99 (server "provider EOS → first audio" **proxy**, labeled as proxy) using `histogram_quantile(..., sum(rate(voice_turn_provider_eos_to_first_audio_duration_seconds_bucket{channel=~"$channel",execution_mode=~"$execution_mode"}[5m])) by (le))`.
- Completion rate + sample count: `sum(rate(voice_turn_completions_total{...}[5m])) / clamp_min(sum(rate(voice_turn_attempts_total{...}[5m])), 1)` and `sum(increase(voice_turn_attempts_total{...}[5m]))`.
- Stage latency p95 for `voice_stt_connect_duration_seconds`, `voice_stt_endpoint_duration_seconds`, `voice_stt_utterance_end_delay_seconds`, `voice_llm_first_delta_duration_seconds`, `voice_llm_complete_duration_seconds`, `voice_tts_first_pcm_duration_seconds`, `voice_media_first_send_duration_seconds`, `voice_pipecat_bridge_duration_seconds`.
- Browser reports received/missing: `sum by (status) (rate(voice_playback_summaries_total[$__rate_interval]))`.
- Playback underruns/overruns: `sum(rate(voice_playback_underruns_total[...]))`, `sum(rate(voice_playback_overruns_total[...]))`, plus p95 of `voice_playback_underrun_duration_seconds_bucket`.
- Echo suppression: `sum(rate(voice_echo_suppressed_total[...]))`.
- Interruption-to-silence: `sum by (decision) (rate(voice_interruptions_total[...]))` (see unresolved ambiguity note).
- Provider errors: `sum by (provider, stage) (rate(voice_provider_errors_total[...]))`.
- Worker queue pressure: `sum(voice_worker_active) / clamp_min(sum(voice_worker_capacity), 1)` and p95 `voice_turn_queue_wait_duration_seconds_bucket`.
- Local vs worker comparison: latency p95 grouped `by (le, execution_mode)`.
- App request rate: `sum by (route) (rate(oneone_http_requests_total[$__rate_interval]))`.
- Dropped telemetry: `rate(otelcol_exporter_send_failed_metric_points_total[...])` and `otelcol_exporter_queue_size`.

Add a `release target` text/stat panel stating the 1,200 ms gate is the client/acoustic harness measurement (benchmark/replay), not a server histogram.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 7 passed.

- [ ] **Step 5: Commit**

```bash
git add deploy/dashboards/grafana/dashboards/voice-observability.json backend/tests/test_voice_observability_dashboards.py
git commit -m "feat: add the voice observability dashboard json"
```

---

### Task 6: Pin the OTel→Prometheus name contract and rule out duplication

**Files:**
- Modify: `backend/tests/test_voice_observability_dashboards.py`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the spec §4 instrument names, the dashboard JSON (Task 5), the alert rules (Task 3).
- Produces: `CONTRACT` (instrument list), `prom_name(otel_name, kind, unit)`, and assertions that every `voice_*`/`oneone_*`/`otelcol_*` identifier used in dashboard or alert exprs comes from the contract, that no high-cardinality label is grouped by, and that `backend/app/observability.py` contains no voice metric.

- [ ] **Step 1: Write the failing test**

```python
import re

COLLECTOR_PREFIXES = ("otelcol_",)
APP_PREFIXES = ("oneone_",)


def _contract_names() -> set[str]:
    histograms = [
        "voice.stt.connect.duration",
        "voice.stt.endpoint.duration",
        "voice.stt.utterance_end.delay",
        "voice.turn.queue_wait.duration",
        "voice.llm.first_delta.duration",
        "voice.llm.complete.duration",
        "voice.tts.first_pcm.duration",
        "voice.media.first_send.duration",
        "voice.turn.provider_eos_to_first_audio.duration",
        "voice.turn.start_to_first_audio.duration",
        "voice.pipecat.bridge.duration",
        "voice.playback.duration",
        "voice.playback.underrun.duration",
        "voice.carrier.mark.duration",
    ]
    counters = [
        "voice.turn.attempts", "voice.turn.completions", "voice.turn.cancellations",
        "voice.turn.timeouts", "voice.turn.failures", "voice.worker.admissions",
        "voice.ownership.losses", "voice.relay.reconnects", "voice.echo.suppressed",
        "voice.interruptions", "voice.stale_audio.discarded", "voice.playback.summaries",
        "voice.playback.underruns", "voice.playback.overruns", "voice.carrier.marks",
        "voice.provider.errors",
    ]
    gauges = ["voice.sessions.active", "voice.worker.active", "voice.worker.capacity"]
    names: set[str] = set()
    for name in counters:
        names.add(prom_name(name, "counter", ""))
    for name in gauges:
        names.add(prom_name(name, "gauge", ""))
    for name in histograms:
        base = prom_name(name, "histogram", "s")
        names |= {base, f"{base}_bucket", f"{base}_sum", f"{base}_count"}
    return names


UNIT_SUFFIX = {"": "", "1": "", "s": "seconds", "ms": "milliseconds", "By": "bytes"}


def prom_name(otel_name: str, kind: str, unit: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_:]", "_", otel_name)
    suffix = UNIT_SUFFIX[unit]
    if suffix and not name.endswith(f"_{suffix}"):
        name = f"{name}_{suffix}"
    if kind == "counter" and not name.endswith("_total"):
        name = f"{name}_total"
    return name


def _exprs():
    dash = json.loads(
        (ROOT / "deploy/dashboards/grafana/dashboards/voice-observability.json").read_text()
    )
    for panel in dash["panels"]:
        for target in panel.get("targets", []):
            yield target.get("expr", "")
    alerts = yaml.safe_load((ROOT / "deploy/dashboards/prometheus/voice-alerts.yml").read_text())
    for group in alerts["groups"]:
        for rule in group["rules"]:
            yield rule["expr"]


def test_every_referenced_metric_is_in_the_contract():
    allowed = _contract_names()
    for expr in _exprs():
        for ident in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", expr):
            if ident.startswith("voice_"):
                assert ident in allowed, ident


def test_no_high_cardinality_labels_in_queries():
    forbidden = ("session_ref", "turn_id", "playback_id", "voice_name", "model")
    for expr in _exprs():
        group_by = re.findall(r"by\s*\(([^)]*)\)", expr)
        for clause in group_by:
            for label in forbidden:
                assert label not in clause, (expr, label)


def test_voice_metrics_are_not_duplicated_into_app_metrics():
    source = (ROOT / "backend/app/observability.py").read_text()
    assert "voice_" not in source and "voice." not in source
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL for at least one referenced identifier not in the contract (the test is written after the artifacts exist; it fails until the `CONTRACT` list and `prom_name` are added and any drift is corrected).

- [ ] **Step 3: Reconcile the artifacts with the contract**

Add the `CONTRACT`/`prom_name` helpers. If the test flags a name, correct the dashboard or alert expression to the contract name (do not rename the contract to match a typo). Note in a module comment that `otelcol_*` names are Collector-version-dependent (`0.166.0`) and confirmed by the Task 10 live scrape (pending).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 10 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/tests/test_voice_observability_dashboards.py deploy/dashboards
git commit -m "test: pin the otel to prometheus metric name contract"
```

---

### Task 7: Add the opt-in `dashboards` Compose profile

**Files:**
- Modify: `docker-compose.observability.yml`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the Collector config (Task 1), Prometheus/Grafana config dirs (Tasks 2–5).
- Produces: `prometheus` and `grafana` services with `profiles: ["dashboards"]`, loopback ports `127.0.0.1:9090:9090` and `127.0.0.1:3001:3000`, pinned images, and the collector in both profiles.

- [ ] **Step 1: Write the failing test**

```python
def test_dashboards_profile_is_opt_in_and_loopback_only():
    compose = yaml.safe_load((ROOT / "docker-compose.observability.yml").read_text())
    services = compose["services"]
    assert services["prometheus"]["profiles"] == ["dashboards"]
    assert services["grafana"]["profiles"] == ["dashboards"]
    assert set(services["otel-collector"]["profiles"]) == {"observability", "dashboards"}
    assert "127.0.0.1:9090:9090" in services["prometheus"]["ports"]
    assert "127.0.0.1:3001:3000" in services["grafana"]["ports"]
    for name in ("prometheus", "grafana", "otel-collector"):
        assert ":latest" not in services[name]["image"]
    assert "${GRAFANA_ADMIN_PASSWORD" in str(services["grafana"]["environment"])
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `KeyError: 'prometheus'`.

- [ ] **Step 3: Add the profile**

In `docker-compose.observability.yml`: set `otel-collector.profiles: ["observability", "dashboards"]`; add `prometheus` (`image: prom/prometheus:v2.55.0`, `profiles: ["dashboards"]`, `command` with `--config.file=/etc/prometheus/prometheus.yml`, `--storage.tsdb.retention.time=15d`, and `--web.listen-address=0.0.0.0:9090`; mount `./deploy/dashboards/prometheus` to `/etc/prometheus:ro`; port `127.0.0.1:9090:9090`; `depends_on: [otel-collector]`) and `grafana` (`image: grafana/grafana:11.3.0`, `profiles: ["dashboards"]`, `environment` with `GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:?Set GRAFANA_ADMIN_PASSWORD in .env}`, `GF_USERS_ALLOW_SIGN_UP: "false"`; mount provisioning and dashboards dirs read-only; port `127.0.0.1:3001:3000`; `depends_on: [prometheus]`). Add a comment that the `dashboards` profile can run without `observability`, but voice panels fill only when the shared collector is up (`otel-collector` now belongs to both profiles). Note that without the observability profile the collector's Jaeger trace exporter retries and drops (bounded, non-fatal) — acceptable for a metrics-only run.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 11 passed.

Manual (if the daemon is running): `docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile dashboards config` → exit 0. If the daemon is stopped, record the check as pending.

- [ ] **Step 5: Commit**

```bash
git add docker-compose.observability.yml backend/tests/test_voice_observability_dashboards.py
git commit -m "feat: add the opt-in prometheus and grafana dashboards profile"
```

---

### Task 8: Write the operational runbook with saved searches

**Files:**
- Create: `docs/VOICE_OBSERVABILITY_RUNBOOK.md`
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: the profile commands, dashboard UID `voice-observability`, the three join keys.
- Produces: a runbook with sections "Enable the stack", "Saved searches by session_ref / turn_id / trace_id", "Alerts and response", "Disable telemetry", "Log route".

- [ ] **Step 1: Write the failing test**

```python
def _runbook() -> str:
    return (ROOT / "docs/VOICE_OBSERVABILITY_RUNBOOK.md").read_text()


def test_runbook_has_saved_searches_and_operations():
    text = _runbook()
    assert "--profile observability --profile dashboards" in text
    for key in ("session_ref", "turn_id", "trace_id"):
        assert key in text
    assert "jaeger" in text.lower() and "/trace/" in text
    assert "ONEONE_OTEL_ENDPOINT=" in text  # disable export
    assert "ONEONE_METRICS_TOKEN" in text  # token-protected scrape note
    assert "filelog" in text.lower()  # documented single-route option
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `FileNotFoundError: docs/VOICE_OBSERVABILITY_RUNBOOK.md`.

- [ ] **Step 3: Write the runbook**

Document: the combined `--profile observability --profile dashboards` command and loopback URLs (Grafana `http://127.0.0.1:3001`, Prometheus `http://127.0.0.1:9090`, Jaeger `http://127.0.0.1:16686`); saved searches:
- `session_ref`: JSON log query `{service="oneone-api"} | json | session_ref="<ref>"`; Jaeger search by tag `session_ref=<ref>`; note `session_ref` is never a metric label, so Prometheus cannot group by it.
- `turn_id`: JSON log query `turn_id="t3"`; Jaeger tag `turn_id=t3`.
- `trace_id`: Jaeger `/trace/<32-hex>`; JSON log filter `trace_id="<32-hex>"`.
Alert response table mapping the five alert names to first checks; a "disable export" fallback (`ONEONE_OTEL_ENDPOINT=`); the token-protected `/metrics` scrape note (`authorization.credentials_file`); and the single-log-route statement (JSON stdout; `filelog` is the documented single-route option, not enabled here).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 12 passed.

- [ ] **Step 5: Commit**

```bash
git add docs/VOICE_OBSERVABILITY_RUNBOOK.md backend/tests/test_voice_observability_dashboards.py
git commit -m "docs: add the voice observability runbook with saved searches"
```

---

### Task 9: Add the canary procedure, gate report, and env documentation

**Files:**
- Create: `docs/VOICE_OBSERVABILITY_CANARY.md`
- Create: `docs/superpowers/reports/2026-12-10-voice-observability-pr4-canary-report.md`
- Modify: `.env.example` (after the OTEL block, ~line 305)
- Test: `backend/tests/test_voice_observability_dashboards.py`

**Interfaces:**
- Consumes: `scripts/benchmark_voice.py`, `scripts/smoke_voice_workers.py`, `scripts/replay_voice.mjs`.
- Produces: a procedure doc, a gate report template with `pending` values, and `GRAFANA_ADMIN_PASSWORD`/`PROMETHEUS_RETENTION` docs.

- [ ] **Step 1: Write the failing test**

```python
def test_canary_procedure_reuses_scripts_and_marks_infra():
    text = (ROOT / "docs/VOICE_OBSERVABILITY_CANARY.md").read_text()
    for script in ("benchmark_voice.py", "smoke_voice_workers.py", "replay_voice.mjs"):
        assert script in text
    assert "infra" in text.lower()


def test_gate_report_numbers_are_pending():
    text = (
        ROOT / "docs/superpowers/reports/2026-12-10-voice-observability-pr4-canary-report.md"
    ).read_text()
    for gate in ("p95", "25 ms", "underrun", "completion"):
        assert gate in text
    assert text.count("pending") >= 5
    assert "cannot be produced in this environment" in text


def test_env_example_documents_dashboards_settings():
    text = (ROOT / ".env.example").read_text()
    assert "GRAFANA_ADMIN_PASSWORD=" in text
    assert "PROMETHEUS_RETENTION" in text
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: FAIL with `FileNotFoundError` for the canary doc.

- [ ] **Step 3: Write the procedure, report, and env entries**

- `docs/VOICE_OBSERVABILITY_CANARY.md`: telemetry-disabled vs telemetry-enabled at equal concurrency; ≥100 ordinary turns per primary browser/model config for p95 (p99 exploratory); separate cold/warm and retrieval/tool turns; count timeouts, failures, missing summaries; report headless PCM and browser render estimates separately from live audible latency. Script roles and infra needs: `benchmark_voice.py` (needs a deployed voice endpoint + provider keys + a mono 16 kHz WAV; `--replay` drives the Node harness), `smoke_voice_workers.py` (infra-dependent: `docker-compose.test.yml` services, migrated DB, `oneone-voice-review:local` with `INSTALL_AUDIO=true`), `replay_voice.mjs` (offline Node, no network). Gates from the spec: p95 end-of-caller-speech→first-audible < 1,200 ms; ≤25 ms additional p95 from telemetry; no material increase in underruns, completion failures, or interruption-to-silence. Fallback: `ONEONE_OTEL_ENDPOINT=` empty.
- The gate report: a table with gate/target/disabled arm/enabled arm/delta, every arm value `pending`, an environment note "live canary numbers cannot be produced in this environment", and a "PR 4 verification evidence" table populated by Task 10.
- `.env.example`: add `GRAFANA_ADMIN_PASSWORD=` (comment: required before the `dashboards` profile will start), `PROMETHEUS_RETENTION=15d`, and a note that the app scrape needs a bearer token file when `ONEONE_METRICS_TOKEN` is set.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: 15 passed.

- [ ] **Step 5: Commit**

```bash
git add docs/VOICE_OBSERVABILITY_CANARY.md docs/superpowers/reports/2026-12-10-voice-observability-pr4-canary-report.md .env.example backend/tests/test_voice_observability_dashboards.py
git commit -m "docs: add the voice observability canary procedure and gate report"
```

---

### Task 10: Regression slice, manual validation, and gate sign-off

**Files:**
- Modify: `docs/superpowers/reports/2026-12-10-voice-observability-pr4-canary-report.md` (verification evidence row)
- Test: `backend/tests/test_voice_observability_dashboards.py` (final run)

**Interfaces:**
- Consumes: every artifact from Tasks 1–9.
- Produces: a passing structural suite, a recorded manual-check status per tool, and a gate report that states each unrun check as pending.

- [ ] **Step 1: Run the PR 4 structural suite**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_observability_dashboards.py -q`
Expected: all passed.

- [ ] **Step 2: Run the PR 1 deployment regression to prove nothing regressed**

Run: `.venv\Scripts\python.exe -m pytest tests/test_deployment_observability_config.py tests/test_telemetry.py -q`
Expected: all passed (the metrics-pipeline change must not break the PR 1 collector assertions).

- [ ] **Step 3: Attempt the manual validations (record status, never assume)**

Run: `docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile observability --profile dashboards config`
Run (only if `promtool` is installed): `promtool check rules deploy/dashboards/prometheus/voice-alerts.yml`
Expected: exit 0 each. If the Docker daemon is stopped or `promtool` is absent, record that specific check as **pending**. Do not run a live scrape or claim a dashboard renders; note "live scrape confirmation of `otelcol_*` names pending".

- [ ] **Step 4: Record the evidence in the gate report**

Add/extend the "PR 4 verification evidence" table: one row per command above with the literal result (`passed` / `pending` + reason). Keep every canary gate value `pending`.

- [ ] **Step 5: Confirm the working tree is only PR 4 artifacts and commit**

Run: `git status --short` — expect only PR 4 files plus the plan doc. Then:

```bash
git add docs/superpowers/reports/2026-12-10-voice-observability-pr4-canary-report.md
git commit -m "docs: record pr4 verification evidence and gate status"
```

---

## PR 4 acceptance

- The Collector metrics pipeline contains `redaction`, exports via `prometheus`, and has no sampler; one JSON log route, no `filelog` (Task 1).
- Prometheus scrapes the Collector `:8889`, the Collector internal `:8888`, and the app `:8000/metrics`; rules load from `voice-alerts.yml` (Task 2).
- The dashboard covers p50/p95/p99, completion rate + sample counts, stage latency, browser reports, under/overruns, echo, interruption-to-silence, provider errors, and worker queue pressure, filterable by `channel` and `execution_mode` with a local-vs-worker comparison (Task 5).
- Alert rules have minimum-traffic guards, severities, and `for` windows (Task 3).
- Every metric identifier used in the dashboard/alerts comes from the pinned OTel→Prometheus contract; no high-cardinality label is grouped by; voice metrics are not duplicated into the app `/metrics` (Task 6).
- The `dashboards` profile is opt-in and loopback-only with pinned images and a required Grafana password; `docker compose config` is pending if the daemon is stopped (Task 7).
- The runbook links saved searches by `session_ref`, `turn_id`, and `trace_id` (Task 8).
- The canary procedure reuses the three scripts and marks infra-dependent ones; the gate report marks all live numbers pending, never fabricated (Task 9).
- Structural pytest passes; manual checks are recorded as passed or pending with a reason (Tasks 1–10).

## Unresolved ambiguities

- **PR 2/PR 3 plans absent.** This tree has no PR 2/PR 3 plan files, so the exact instrument names beyond spec §4 are unconfirmed. This plan uses the spec §4 names and requires PR 2/PR 3 to emit them; a rename there must update `CONTRACT` in Task 6.
- **Interruption-to-silence metric.** The spec lists `voice.interruptions{decision}` and `voice.stale_audio.discarded{reason}` but no dedicated "interrupted-to-silence" counter. The dashboard uses `voice_interruptions_total` grouped by `decision`; if PR 3 adds an explicit metric, update the panel and contract.
- **Collector internal metric names.** `otelcol_exporter_send_failed_metric_points_total`, `otelcol_exporter_send_failed_spans_total`, and `otelcol_exporter_queue_size` are version-dependent (`0.166.0`); the "dropped telemetry" alert/dashboard names are pinned but need a live scrape to confirm (pending in Task 10).
- **Grafana/Prometheus image tags.** `grafana/grafana:11.3.0` and `prom/prometheus:v2.55.0` are chosen but not yet verified to exist in this environment; Task 10 records tag confirmation as pending if the daemon is stopped.
- **Prometheus duration value for the acoustic gate.** The 1,200 ms gate is client-measured; the alert threshold `> 1.2` on the server proxy is a deliberate proxy, documented as such. The real gate value lives only in the canary report.
- **App `/metrics` auth.** Whether the target deployment sets `ONEONE_METRICS_TOKEN` is unknown; the scrape config defaults to unauthenticated with a documented token-file variant.
