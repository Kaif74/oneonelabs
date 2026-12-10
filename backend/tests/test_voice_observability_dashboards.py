"""Structural tests for the PR 4 voice-observability verification layer.

These tests lint deployment artifacts (Collector config, Prometheus scrape and
alert rules, Grafana provisioning and dashboard JSON, Compose profiles) and the
operator docs. They are pure structure checks: they do not start Docker, scrape
a live Prometheus, or produce canary numbers. Anything that needs a running
daemon or a live call is recorded as pending in the canary gate report.
"""

from pathlib import Path

import json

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
