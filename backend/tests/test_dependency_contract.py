from importlib.metadata import version


def test_otel_sdk_and_exporter_are_pinned():
    assert version("opentelemetry-sdk") == "1.45.1"
    assert version("opentelemetry-exporter-otlp-proto-http") == "1.45.1"
    assert version("opentelemetry-api") == "1.45.1"


def test_pipecat_stays_pinned():
    assert version("pipecat-ai") == "1.14.0"
