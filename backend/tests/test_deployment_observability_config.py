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
    telemetry_metrics = config["service"]["telemetry"]["metrics"]
    # The pinned contrib 0.166.0 build ignores the legacy `address` key, which
    # left internal telemetry bound to localhost. The declarative pull reader
    # binds all interfaces and keeps the type/unit suffixes.
    assert "address" not in telemetry_metrics
    assert telemetry_metrics["readers"] == [
        {
            "pull": {
                "exporter": {
                    "prometheus": {
                        "host": "0.0.0.0",
                        "port": 8888,
                        "without_type_suffix": False,
                        "without_units": False,
                    }
                }
            }
        }
    ]


def test_collector_metrics_pipeline_redacts_and_stays_silent():
    config = yaml.safe_load((ROOT / "deploy/otel/collector-config.yaml").read_text())
    expected = ["memory_limiter", "attributes", "redaction", "batch"]
    assert config["service"]["pipelines"]["traces"]["processors"] == expected
    # Metrics must run through the same allowlist/redaction chain as traces.
    assert config["service"]["pipelines"]["metrics"]["processors"] == expected
    # ``silent`` keeps the redaction processor's own audit attributes from
    # becoming metric labels.
    assert config["processors"]["redaction"]["summary"] == "silent"
    # The worker id is the Prometheus `instance` label; dropping it merges all
    # workers into one series and makes fleet saturation wrong.
    assert "service.instance.id" in config["processors"]["redaction"]["allowed_keys"]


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
