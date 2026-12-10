from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_collector_config_has_resilience_and_redaction():
    config = yaml.safe_load((ROOT / "deploy/otel/collector-config.yaml").read_text())
    assert "otlp" in config["receivers"]
    processors = config["processors"]
    for required in ("memory_limiter", "redaction", "batch"):
        assert required in processors
    assert config["exporters"]["otlp/jaeger"]["sending_queue"]
    assert "retry_on_failure" in config["exporters"]["otlp/jaeger"]
    assert "traces" in config["service"]["pipelines"]
    assert "metrics" in config["service"]["pipelines"]
    assert config["exporters"]["prometheus"]["endpoint"].endswith(":8889")
    assert "health_check" in config["extensions"]
    assert config["service"]["telemetry"]["metrics"]["address"] == ":8888"


def test_collector_metrics_pipeline_redacts_and_stays_silent():
    config = yaml.safe_load((ROOT / "deploy/otel/collector-config.yaml").read_text())
    expected = ["memory_limiter", "attributes", "redaction", "batch"]
    assert config["service"]["pipelines"]["traces"]["processors"] == expected
    # Metrics must run through the same allowlist/redaction chain as traces.
    assert config["service"]["pipelines"]["metrics"]["processors"] == expected
    # ``silent`` keeps the redaction processor's own audit attributes from
    # becoming metric labels.
    assert config["processors"]["redaction"]["summary"] == "silent"


def test_compose_profile_is_opt_in():
    compose = yaml.safe_load((ROOT / "docker-compose.observability.yml").read_text())
    services = compose["services"]
    assert services["otel-collector"]["profiles"] == ["observability", "dashboards"]
    assert services["jaeger"]["profiles"] == ["observability"]
    backend_env = services["backend"]["environment"]
    assert "ONEONE_OTEL_ENDPOINT" in backend_env


def test_env_example_documents_off_by_default():
    text = (ROOT / ".env.example").read_text()
    assert "ONEONE_OTEL_ENDPOINT=" in text
    assert "ONEONE_OTEL_AUTH_TOKEN=" in text
