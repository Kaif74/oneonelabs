from fastapi.testclient import TestClient

from app import main, telemetry
from app.core.config import get_settings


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


def test_lifespan_shuts_down_telemetry(monkeypatch):
    shutdown_calls = []
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(main, "configure_logging", lambda **kw: None)
    monkeypatch.setattr(main, "configure_telemetry", lambda **kw: True)
    monkeypatch.setattr(
        main, "shutdown_telemetry", lambda **kw: shutdown_calls.append(kw)
    )

    app = main.create_app(init_storage=True)
    with TestClient(app) as client:
        assert client.get("/metrics").status_code == 200

    assert shutdown_calls == [
        {"timeout_seconds": get_settings().otel_export_timeout_seconds}
    ]


def test_api_server_disables_uvicorn_logging_and_access_log(monkeypatch):
    import uvicorn

    from app import api_server

    captured = {}

    class FakeServer:
        def __init__(self, config):
            captured["config"] = config

        def run(self):
            captured["ran"] = True

    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    api_server.main()

    config = captured["config"]
    # Uvicorn's access line (raw request line + query) and its own plain-text
    # logs must stay inside the JSON logging/redaction pipeline.
    assert config.access_log is False
    assert config.log_config is None
    # ``--proxy-headers`` behavior is preserved.
    assert config.proxy_headers is True
    assert captured["ran"] is True
