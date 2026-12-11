from app.core.config import Settings


def test_otel_defaults_are_off(monkeypatch):
    for key in ("ONEONE_OTEL_ENDPOINT", "ONEONE_OTEL_SERVICE_NAME", "ONEONE_OTEL_AUTH_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    s = Settings(_env_file=None)
    assert s.otel_endpoint == ""
    assert s.otel_traces_sampler == "parentbased_always_on"
    assert s.otel_export_timeout_seconds == 5
    assert s.otel_console_export is False


def test_otel_overrides_from_env(monkeypatch):
    monkeypatch.setenv("ONEONE_OTEL_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("ONEONE_OTEL_SERVICE_NAME", "oneone-api")
    s = Settings(_env_file=None)
    assert s.otel_endpoint == "http://collector:4318"
    assert s.otel_service_name == "oneone-api"
