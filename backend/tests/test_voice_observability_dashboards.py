"""Structural tests for the PR 4 voice-observability verification layer.

These tests lint deployment artifacts (Collector config, Prometheus scrape and
alert rules, Grafana provisioning and dashboard JSON, Compose profiles) and the
operator docs. They are pure structure checks: they do not start Docker, scrape
a live Prometheus, or produce canary numbers. Anything that needs a running
daemon or a live call is recorded as pending in the canary gate report.
"""

import json
import re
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


def test_completion_fraction_preserves_sub_hertz_rates():
    alert = _rules()["VoiceCompletionRateDrop"]["expr"]
    attempts = "sum(rate(voice_turn_attempts_total[10m]))"
    assert f"/ {attempts} < 0.9" in alert
    assert f"and {attempts} >= 0.1" in alert

    panel = next(p for p in _dashboard()["panels"] if p["title"] == "Turn completion rate")
    numerator, denominator = panel["targets"][0]["expr"].split(" / ")
    assert "voice_turn_completions_total" in numerator
    expected = numerator.replace("voice_turn_completions_total", "voice_turn_attempts_total")
    assert denominator == f"({expected} > 0)"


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


def test_unlabelled_series_are_not_filtered_by_channel_variables():
    dash = _dashboard()
    panels = {panel["title"]: panel for panel in dash["panels"]}

    def expr_text(title):
        return " ".join(target.get("expr", "") for target in panels[title]["targets"])

    # Playback summaries are recorded by the transport and carry no
    # channel/execution_mode label, so a filtered query would go blank.
    for title in (
        "Browser reports received / missing",
        "Playback underruns (rate + p95 duration)",
        "Playback overruns (rate)",
    ):
        assert "channel" not in expr_text(title), title
    # Queue wait is provider- and channel-agnostic by design.
    queue_title = "Worker queue pressure (active / capacity) and queue wait p95"
    assert "voice_turn_queue_wait_duration_seconds" in expr_text(queue_title)
    assert "channel" not in expr_text(queue_title)


# --- OTel -> Prometheus name contract (spec section 4) ---------------------
#
# The collector `prometheus` exporter converts OTel dotted instrument names to
# Prometheus underscore names and appends the unit suffix; counters gain `_total`
# and histograms gain `_bucket`/`_sum`/`_count`. This maps the spec section 4
# instruments to the names the dashboard and alerts may reference. If PR 2/PR 3
# rename an instrument, update this list (do not rename it to match a typo).
#
# NOTE: `otelcol_*` names (dropped-telemetry alert/panel) are
# collector-version-dependent (contrib 0.166.0) and are confirmed only by a
# live scrape; that confirmation is PENDING (see Task 10). The `_total` suffix
# on `otelcol_exporter_send_failed_metric_points_total` is pinned by the
# declarative pull reader in deploy/otel/collector-config.yaml
# (`without_type_suffix: false`).

COLLECTOR_PREFIXES = ("otelcol_",)
APP_PREFIXES = ("oneone_",)

#: Explicit expected names for the non-voice metrics the dashboard and alerts
#: reference. These are written out rather than derived from `prom_name` so the
#: contract test can catch a wrong name instead of re-deriving the bug it is
#: meant to guard. `oneone_http_requests_total` comes from the app's
#: request-only /metrics; the `otelcol_*` names come from the collector's own
#: service telemetry at otel-collector:8888.
APP_METRICS: frozenset[str] = frozenset({"oneone_http_requests_total"})
COLLECTOR_METRICS: frozenset[str] = frozenset(
    {
        "otelcol_exporter_send_failed_metric_points_total",
        "otelcol_exporter_queue_size",
    }
)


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
            elif ident.startswith(APP_PREFIXES):
                # Guards the app-metric names independently of `prom_name`.
                assert ident in APP_METRICS, ident
            elif ident.startswith(COLLECTOR_PREFIXES):
                # Guards the collector-internal names (the `_total` suffix is
                # pinned by the pull-reader config, not by `prom_name`).
                assert ident in COLLECTOR_METRICS, ident


_BY_RE = re.compile(r"\bby\s*\(([^)]*)\)")
#: A label matcher inside a `{...}` selector, e.g. `channel=~"$channel"`.
_MATCHER_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=~?\s*"')


def _voice_query_labels() -> set[str]:
    """Labels a voice-metric query groups by (`by (...)`) or matches (`{...}`).

    Only expressions that reference a `voice_*` metric are considered, because
    those are the metrics that traverse the Collector's `redaction` processor.
    `le` is Prometheus's histogram bucket label (not an OTel attribute) and the
    `oneone_*`/`otelcol_*` metrics are scraped directly, never redacted, so both
    are intentionally out of scope.
    """
    labels: set[str] = set()
    for expr in _exprs():
        if "voice_" not in expr:
            continue
        for clause in _BY_RE.findall(expr):
            labels.update(part.strip() for part in clause.split(",") if part.strip())
        labels.update(_MATCHER_RE.findall(expr))
    labels.discard("le")
    return labels


def test_voice_query_labels_are_redaction_allowlisted():
    """Every label used in a dashboard/alert voice query survives redaction.

    Regression guard for `status`/`decision`, which the dashboard grouped by but
    which were missing from `redaction.allowed_keys`, so the exporter dropped
    them and the panels collapsed to empty labels.
    """
    allowed = set(_collector()["processors"]["redaction"]["allowed_keys"])
    labels = _voice_query_labels()
    assert {"status", "decision"} <= labels
    for label in sorted(labels):
        assert label in allowed, label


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
    grafana = services["grafana"]
    assert grafana["environment"]["GF_SECURITY_ADMIN_PASSWORD"] == "${GRAFANA_ADMIN_PASSWORD:-}"
    shell, flags, startup = grafana["entrypoint"]
    assert (shell, flags) == ("/bin/sh", "-ec")
    assert startup.index("$${GF_SECURITY_ADMIN_PASSWORD:?") < startup.index("exec /run.sh")


def test_overlay_honors_explicitly_empty_endpoint_for_every_exporter():
    compose = yaml.safe_load((ROOT / "docker-compose.observability.yml").read_text())
    for name in ("backend", "voice-worker-a", "voice-worker-b"):
        endpoint = compose["services"][name]["environment"]["ONEONE_OTEL_ENDPOINT"]
        assert endpoint == "${ONEONE_OTEL_ENDPOINT-http://otel-collector:4318}"


def _runbook() -> str:
    return (ROOT / "docs/VOICE_OBSERVABILITY_RUNBOOK.md").read_text()


def test_runbook_has_saved_searches_and_operations():
    text = _runbook()
    assert "--profile observability --profile dashboards" in text
    for key in ("session_ref", "turn_id", "trace_id"):
        assert key in text
    assert "jaeger" in text.lower() and "/trace/" in text
    assert "ONEONE_OTEL_ENDPOINT=" in text  # disable export
    assert "--force-recreate backend voice-worker-a voice-worker-b" in text
    assert "stop grafana prometheus otel-collector jaeger" in text
    assert "--profile dashboards down" not in text
    assert "ONEONE_METRICS_TOKEN" in text  # token-protected scrape note
    assert "filelog" in text.lower()  # documented single-route option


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
