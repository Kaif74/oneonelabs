"""Structural tests for the PR 4 voice-observability verification layer.

These tests lint deployment artifacts (Collector config, Prometheus scrape and
alert rules, Grafana provisioning and dashboard JSON, Compose profiles) and the
operator docs. They are pure structure checks: they do not start Docker, scrape
a live Prometheus, or produce canary numbers. Anything that needs a running
daemon or a live call is recorded as pending in the canary gate report.
"""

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
