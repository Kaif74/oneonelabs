from fastapi.testclient import TestClient


def test_workspace_overview(client: TestClient) -> None:
    response = client.get("/api/v1/analytics/overview")
    assert response.status_code == 200
    body = response.json()

    assert body["days"] == 7
    assert len(body["series"]) == 7
    assert len(body["stats"]) == 6
    assert {stat["key"] for stat in body["stats"]} == {
        "conversations",
        "avg_duration",
        "total_cost",
        "avg_cost",
        "llm_cost",
        "avg_llm_cost",
    }

    summary = body["summary"]
    assert summary["conversations"] >= 500
    assert 60 <= summary["success_rate"] <= 100
    assert summary["total_cost"] > 0
    assert summary["calls"] >= 1
    assert summary["tools"] == 7
    assert summary["channels"] == 5
    assert summary["campaigns_active"] == 1

    assert len(body["by_agent"]) == 4
    hotel = body["by_agent"][0]
    assert hotel["id"] == "hotel-reservation-agent"
    assert hotel["conversations"] >= 120
    assert len(hotel["trend"]) == 7

    assert any(item["label"] == "Booked" for item in body["outcomes"])
    assert 0 < sum(item["value"] for item in body["outcomes"]) <= summary["conversations"]
    assert len(body["evaluations"]) == 5


def test_timeseries_and_agent_analytics(client: TestClient) -> None:
    series = client.get(
        "/api/v1/analytics/timeseries",
        params={"days": 14, "agent_id": "hotel-reservation-agent"},
    )
    assert series.status_code == 200
    body = series.json()
    assert body["days"] == 14
    assert len(body["series"]) == 14
    assert len(body["stats"]) == 6

    agents = client.get("/api/v1/analytics/agents").json()
    assert len(agents) == 4
    assert agents[0]["conversations"] >= agents[-1]["conversations"]

    detail = client.get("/api/v1/analytics/agents/hotel-reservation-agent")
    assert detail.status_code == 200
    agent = detail.json()
    assert agent["agent_name"] == "Hotel Reservation Agent"
    assert agent["summary"]["conversations"] >= 120
    assert agent["summary"]["tests"] == 5
    assert agent["summary"]["channels"] == 1
    assert agent["summary"]["tools"] == 3
    assert agent["summary"]["campaigns_active"] == 0
    assert len(agent["series"]) == 7
    assert len(agent["stats"]) == 6
    labels = {item["label"] for item in agent["cost_breakdown"]}
    assert labels <= {"LLM inference", "Telephony", "Unclassified"}
    assert not labels & {"Speech to text", "Text to speech", "Platform"}
    assert round(sum(item["value"] for item in agent["cost_breakdown"])) == 100
    assert 0 < sum(item["value"] for item in agent["outcomes"]) <= agent["summary"]["conversations"]
    assert agent["latency"] == {
        "stt_ms": 0,
        "llm_ms": 0,
        "tts_ms": 0,
        "total_ms": 0,
        "available": False,
    }
    assert agent["sentiment"]["positive"] > 0

    missing = client.get("/api/v1/analytics/agents/missing")
    assert missing.status_code == 404

    invalid = client.get("/api/v1/analytics/overview", params={"days": 0})
    assert invalid.status_code == 422


def test_analytics_health_reads_snapshot_state(client: TestClient) -> None:
    response = client.get("/api/v1/analytics/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["module"] == "analytics"
    assert body["snapshots"] >= 1
