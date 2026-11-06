from fastapi.testclient import TestClient

from app.core.config import get_settings


def test_metrics_expose_request_counters(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200

    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert "# TYPE oneone_http_requests_total counter" in body
    assert 'oneone_http_requests_total{method="GET",route="/healthz",status="200"}' in body
    assert "# TYPE oneone_http_request_duration_seconds summary" in body
    assert 'oneone_http_request_duration_seconds_count{method="GET",route="/healthz"}' in body
    assert "oneone_app_info{" in body
    assert "oneone_process_start_time_seconds" in body


def test_metrics_use_route_templates_not_raw_paths(client: TestClient) -> None:
    client.get("/api/v1/agents/does-not-exist")
    body = client.get("/metrics").text
    assert "does-not-exist" not in body


def test_metrics_token_is_enforced_when_configured(
    client: TestClient, monkeypatch
) -> None:
    settings = get_settings().model_copy(update={"metrics_token": "scrape-me"})
    monkeypatch.setattr("app.main.get_settings", lambda: settings)

    assert client.get("/metrics").status_code == 401
    assert (
        client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code
        == 401
    )
    allowed = client.get(
        "/metrics", headers={"Authorization": "Bearer scrape-me"}
    )
    assert allowed.status_code == 200
    assert "oneone_http_requests_total" in allowed.text
