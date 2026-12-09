from fastapi.testclient import TestClient

from app import main, telemetry


def test_create_app_configures_logging_and_telemetry(monkeypatch):
    calls = {}
    monkeypatch.setattr(main, "configure_logging", lambda **kw: calls.update(logging=kw))
    monkeypatch.setattr(
        main, "configure_telemetry", lambda **kw: calls.update(telemetry=kw) or True
    )
    assert main.create_app(init_storage=False) is not None
    assert calls["logging"]["service_name"] == "oneone-api"
    assert calls["telemetry"]["service_name"] == "oneone-api"
    assert calls["telemetry"]["settings"].otel_endpoint == ""


def test_metrics_endpoint_still_works(monkeypatch):
    telemetry.reset_telemetry_for_tests()
    app = main.create_app(init_storage=False)
    response = TestClient(app).get("/metrics")
    assert response.status_code == 200
    assert "oneone_http_requests_total" in response.text
