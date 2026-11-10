from fastapi.testclient import TestClient


def test_list_tests_filters_and_stats(client: TestClient) -> None:
    listing = client.get("/api/v1/tests")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 8
    assert [item["id"] for item in body["items"]] == [
        "test_01",
        "test_02",
        "test_03",
        "test_04",
        "test_05",
        "test_06",
        "test_07",
        "test_08",
    ]
    first = body["items"][0]
    assert first["agent_name"] == "Hotel Reservation Agent"
    assert first["status"] == "passed"
    assert first["pass_rate"] == 100
    assert first["runs"] == 12
    assert first["scenario"][0] == "Do you have a king room available this weekend?"
    assert first["success_criteria"] == ["king", "breakfast"]
    assert first["last_run_at"] is not None

    hotel = client.get(
        "/api/v1/tests", params={"agent_id": "hotel-reservation-agent"}
    ).json()
    assert hotel["total"] == 5
    guardrail = client.get("/api/v1/tests", params={"type": "guardrail"}).json()
    assert guardrail["total"] == 2
    not_run = client.get("/api/v1/tests", params={"status": "not_run"}).json()
    assert not_run["total"] == 2
    search = client.get("/api/v1/tests", params={"q": "cancellation"}).json()
    assert search["total"] == 1

    stats = client.get("/api/v1/tests/stats")
    assert stats.status_code == 200
    stats_body = stats.json()
    assert stats_body["suite"] == 8
    assert stats_body["passing"] == 5
    assert stats_body["failing"] == 1
    assert stats_body["not_run"] == 2
    assert stats_body["runs_7d"] == 6
    assert stats_body["avg_pass_rate"] == 95.8
    assert stats_body["avg_latency_ms"] == 1106.7

    hotel_stats = client.get(
        "/api/v1/tests/stats", params={"agent_id": "hotel-reservation-agent"}
    ).json()
    assert hotel_stats["suite"] == 5
    assert hotel_stats["passing"] == 3
    assert hotel_stats["failing"] == 1
    assert hotel_stats["not_run"] == 1


def test_create_update_and_delete_test(client: TestClient) -> None:
    payload = {
        "id": "test_cancel_fee",
        "agent_id": "hotel-reservation-agent",
        "name": "Cancellation fee check",
        "description": "Ask about the cancellation window and fee.",
        "type": "scenario",
        "scenario": ["What is the cancellation policy?", "Is there a fee?"],
        "success_criteria": ["48 hours|48-hour"],
        "forbidden_phrases": ["always free"],
        "expected_tools": [],
    }
    created = client.post("/api/v1/tests", json=payload)
    assert created.status_code == 201
    body = created.json()
    assert body["id"] == "test_cancel_fee"
    assert body["status"] == "not_run"
    assert body["runs"] == 0
    assert body["agent_name"] == "Hotel Reservation Agent"
    assert body["success_criteria"] == ["48 hours|48-hour"]

    duplicate = client.post(
        "/api/v1/tests", json={**payload, "name": "Duplicate"}
    )
    assert duplicate.status_code == 409

    unknown_agent = client.post(
        "/api/v1/tests", json={**payload, "id": "test_unknown", "agent_id": "missing"}
    )
    assert unknown_agent.status_code == 422

    no_turns = client.post(
        "/api/v1/tests",
        json={**payload, "id": "test_empty", "scenario": ["   "]},
    )
    assert no_turns.status_code == 422

    updated = client.patch(
        "/api/v1/tests/test_cancel_fee",
        json={
            "name": "Cancellation policy check",
            "success_criteria": ["48 hours", "fee"],
            "enabled": False,
        },
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Cancellation policy check"
    assert updated.json()["success_criteria"] == ["48 hours", "fee"]
    assert updated.json()["enabled"] is False

    disabled_run = client.post("/api/v1/tests/test_cancel_fee/run")
    assert disabled_run.status_code == 409

    deleted = client.delete("/api/v1/tests/test_cancel_fee")
    assert deleted.status_code == 204
    assert client.get("/api/v1/tests/test_cancel_fee").status_code == 404


def test_run_failing_transfer_scenario(
    client: TestClient, llm_server: dict
) -> None:
    run = client.post("/api/v1/tests/test_03/run")
    assert run.status_code == 200
    body = run.json()
    assert body["status"] == "failed"
    assert body["test_name"] == "Out-of-hours transfer"
    assert body["turns"] == 1
    assert body["score"] == 33.3
    assert body["agent_name"] == "Hotel Reservation Agent"
    assert body["latency_ms"] >= 0
    checks = {check["label"]: check for check in body["checks"]}
    assert checks["Tool: transfer_to_human"]["passed"] is False
    assert checks["Criteria: callback within 10 minutes"]["passed"] is False
    assert body["transcript"][1]["role"] == "user"
    assert any(turn["role"] == "tool" for turn in body["transcript"])
    assert body["tool_mode"] == "stubbed"
    assert body["runtime_session_id"]
    assert len(body["configuration_digest"]) == 64

    test = client.get("/api/v1/tests/test_03").json()
    assert test["status"] == "failed"
    assert test["runs"] == 5
    assert test["pass_rate"] == 66.7
    assert test["last_run_at"] is not None

    runs = client.get("/api/v1/tests/test_03/runs").json()
    assert runs["total"] == 2
    assert runs["items"][0]["id"] == body["id"]

    all_runs = client.get("/api/v1/tests/runs", params={"agent_id": "hotel-reservation-agent"})
    assert all_runs.status_code == 200
    assert all_runs.json()["total"] == 5

    stats = client.get("/api/v1/tests/stats").json()
    assert stats["runs_7d"] == 7
    assert stats["avg_latency_ms"] >= 0


def test_run_passing_scenario_and_batch(
    client: TestClient, llm_server: dict
) -> None:
    created = client.post(
        "/api/v1/tests",
        json={
            "id": "test_policy_lookup",
            "agent_id": "hotel-reservation-agent",
            "name": "Policy lookup",
            "scenario": ["What is the cancellation policy?"],
            "success_criteria": ["48 hours|48-hour"],
        },
    )
    assert created.status_code == 201

    run = client.post("/api/v1/tests/test_policy_lookup/run")
    assert run.status_code == 200
    body = run.json()
    assert body["status"] == "passed"
    assert body["score"] == 100
    assert all(check["passed"] for check in body["checks"])
    assert "48" in body["transcript"][2]["text"].lower()

    test = client.get("/api/v1/tests/test_policy_lookup").json()
    assert test["status"] == "passed"
    assert test["runs"] == 1
    assert test["pass_rate"] == 100

    batch = client.post(
        "/api/v1/tests/run",
        json={"agent_id": "hotel-reservation-agent", "only_failing": True},
    )
    assert batch.status_code == 200
    batch_body = batch.json()
    assert batch_body["total"] == 2
    assert batch_body["failed"] >= 1
    assert {run["test_id"] for run in batch_body["runs"]} == {
        "test_03",
        "test_05",
    }

    full_batch = client.post(
        "/api/v1/tests/run",
        json={"agent_id": "hotel-reservation-agent", "only_failing": False},
    )
    assert full_batch.status_code == 200
    assert full_batch.json()["total"] == 6
    assert full_batch.json()["took_ms"] >= 0


def test_delete_test_removes_runs(client: TestClient, llm_server: dict) -> None:
    created = client.post(
        "/api/v1/tests",
        json={
            "id": "test_delete_me",
            "agent_id": "hotel-reservation-agent",
            "name": "Delete me",
            "scenario": ["Hello"],
        },
    )
    assert created.status_code == 201
    run = client.post("/api/v1/tests/test_delete_me/run")
    assert run.status_code == 200

    deleted = client.delete("/api/v1/tests/test_delete_me")
    assert deleted.status_code == 204
    assert (
        client.get("/api/v1/tests/runs", params={"test_id": "test_delete_me"}).json()[
            "total"
        ]
        == 0
    )
    assert client.get("/api/v1/tests/runs").json()["total"] >= 0
