from fastapi.testclient import TestClient


def test_list_campaigns_stats_and_filters(client: TestClient) -> None:
    listing = client.get("/api/v1/campaigns")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 4
    assert [item["id"] for item in body["items"]] == [
        "camp_01",
        "camp_02",
        "camp_03",
        "camp_04",
    ]

    first = body["items"][0]
    assert first["name"] == "October inbound follow-up"
    assert first["agent_name"] == "Lead Qualification Agent"
    assert first["status"] == "running"
    assert first["contacts"] == 420
    assert first["completed"] == 268
    assert first["connect_rate"] == 64
    assert first["meetings_booked"] == 24
    assert first["calling_window_start"] == 9
    assert first["calling_window_end"] == 20
    assert first["max_attempts"] == 3
    assert first["retry_delays_minutes"] == [240, 1440, 4320]

    running = client.get("/api/v1/campaigns", params={"status": "running"}).json()
    assert running["total"] == 1

    drafts = client.get("/api/v1/campaigns", params={"status": "draft"}).json()
    assert drafts["total"] == 1
    assert drafts["items"][0]["id"] == "camp_04"

    lead = client.get(
        "/api/v1/campaigns", params={"agent_id": "lead-qualification-agent"}
    ).json()
    assert lead["total"] == 3

    search = client.get("/api/v1/campaigns", params={"q": "webinar"}).json()
    assert search["total"] == 1

    stats = client.get("/api/v1/campaigns/stats")
    assert stats.status_code == 200
    stats_body = stats.json()
    assert stats_body["total"] == 4
    assert stats_body["active"] == 1
    assert stats_body["scheduled"] == 1
    assert stats_body["paused"] == 0
    assert stats_body["draft"] == 1
    assert stats_body["completed"] == 1
    assert stats_body["contacts"] == 1006
    assert stats_body["reached"] == 578
    assert stats_body["avg_connect_rate"] == 61.0
    assert stats_body["meetings_booked"] == 42
    assert stats_body["dnc_entries"] == 4


def test_campaign_lifecycle(client: TestClient) -> None:
    payload = {
        "id": "camp_test",
        "name": "QA renewal reminders",
        "agent_id": "appointment-reminder-agent",
        "status": "draft",
        "contacts": 50,
        "calling_window_start": 9,
        "calling_window_end": 18,
        "max_attempts": 3,
        "retry_delays_minutes": [240, 1440],
    }
    created = client.post("/api/v1/campaigns", json=payload)
    assert created.status_code == 201
    body = created.json()
    assert body["id"] == "camp_test"
    assert body["agent_name"] == "Appointment Reminder Agent"
    assert body["status"] == "draft"
    assert body["connect_rate"] == 0
    assert body["dnc_synced_at"] is not None

    duplicate_id = client.post("/api/v1/campaigns", json=payload)
    assert duplicate_id.status_code == 409

    updated = client.patch(
        "/api/v1/campaigns/camp_test",
        json={"name": "QA renewals", "contacts": 45, "max_attempts": 2},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "QA renewals"
    assert updated.json()["contacts"] == 45

    started = client.post("/api/v1/campaigns/camp_test/resume")
    assert started.status_code == 200
    assert started.json()["status"] == "running"
    assert started.json()["start_date"] is not None

    paused = client.post("/api/v1/campaigns/camp_test/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    resumed = client.post("/api/v1/campaigns/camp_test/resume")
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "running"

    duplicate = client.post("/api/v1/campaigns/camp_test/duplicate")
    assert duplicate.status_code == 201
    copy = duplicate.json()
    assert copy["id"] != "camp_test"
    assert copy["name"] == "QA renewals (copy)"
    assert copy["status"] == "draft"
    assert copy["completed"] == 0

    deleted = client.delete("/api/v1/campaigns/camp_test")
    assert deleted.status_code == 204
    assert client.get("/api/v1/campaigns/camp_test").status_code == 404
    copied_delete = client.delete(f"/api/v1/campaigns/{copy['id']}")
    assert copied_delete.status_code == 204


def test_campaign_dial_logs_call_and_updates_progress(
    client: TestClient, monkeypatch
) -> None:
    from app.carrier import DialResult

    monkeypatch.setattr(
        "app.api.routes.campaigns.place_outbound_call",
        lambda number, to_number, agent_id=None: DialResult(
            provider_call_id="CA_campaign_test",
            from_number=number.number,
            to_number=to_number,
        ),
    )

    missing_number = client.post("/api/v1/campaigns/camp_01/dial", json={})
    assert missing_number.status_code == 422

    dialed = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert dialed.status_code == 200
    body = dialed.json()
    campaign = body["campaign"]
    call = body["call"]

    assert campaign["completed"] == 269
    assert campaign["connected"] == 172
    assert campaign["connect_rate"] == 64
    assert campaign["status"] == "running"

    assert call["status"] == "in_progress"
    assert call["outcome"] == "Dialing"
    assert call["agent_id"] == "lead-qualification-agent"
    assert call["agent_name"] == "Lead Qualification Agent"
    assert call["phone_number"] == "+1 (646) 555-0192"
    assert call["to_number"] == "+1 (415) 555-0123"
    assert call["provider_call_id"] == "CA_campaign_test"
    assert call["duration_sec"] == 0

    calls = client.get("/api/v1/campaigns/camp_01/calls")
    assert calls.status_code == 200
    assert calls.json()["total"] == 1
    assert calls.json()["items"][0]["id"] == call["id"]

    telephony_calls = client.get(
        "/api/v1/telephony/calls", params={"direction": "outbound"}
    ).json()
    assert telephony_calls["total"] == 3

    not_running = client.post(
        "/api/v1/campaigns/camp_04/dial",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert not_running.status_code == 409


def test_campaign_dial_requires_consent_and_dnc(client: TestClient, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "app.api.routes.campaigns.place_outbound_call",
        lambda number, to_number, agent_id=None: calls.append(to_number),
    )

    client.patch("/api/v1/campaigns/camp_01", json={"consent_confirmed": False})
    blocked = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert blocked.status_code == 409
    assert "consent" in blocked.json()["detail"].lower()

    client.patch("/api/v1/campaigns/camp_01", json={"consent_confirmed": True})
    dnc = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (646) 555-0121"},
    )
    assert dnc.status_code == 409
    assert "do-not-call" in dnc.json()["detail"].lower()
    assert calls == []


def test_campaign_dnc_crud(client: TestClient) -> None:
    listing = client.get("/api/v1/campaigns/dnc")
    assert listing.status_code == 200
    assert listing.json()["total"] == 4

    created = client.post(
        "/api/v1/campaigns/dnc",
        json={
            "phone": "+1 (718) 555-0110",
            "reason": "Requested removal",
            "source": "Manual",
        },
    )
    assert created.status_code == 201
    entry = created.json()
    assert entry["phone"] == "+1 (718) 555-0110"

    duplicate = client.post(
        "/api/v1/campaigns/dnc",
        json={"phone": "+1 (718) 555-0110"},
    )
    assert duplicate.status_code == 409

    stats = client.get("/api/v1/campaigns/stats").json()
    assert stats["dnc_entries"] == 5

    deleted = client.delete(f"/api/v1/campaigns/dnc/{entry['id']}")
    assert deleted.status_code == 204
    assert client.get("/api/v1/campaigns/dnc").json()["total"] == 4


def test_campaign_validation(client: TestClient) -> None:
    unknown_agent = client.post(
        "/api/v1/campaigns",
        json={"name": "Bad campaign", "agent_id": "missing-agent"},
    )
    assert unknown_agent.status_code == 422
    assert "Unknown agent id" in unknown_agent.json()["detail"]

    bad_window = client.post(
        "/api/v1/campaigns",
        json={
            "name": "Bad window",
            "agent_id": "lead-qualification-agent",
            "calling_window_start": 18,
            "calling_window_end": 9,
        },
    )
    assert bad_window.status_code == 422

    missing = client.get("/api/v1/campaigns/missing")
    assert missing.status_code == 404

    bad_status = client.post(
        "/api/v1/campaigns",
        json={
            "name": "Bad status",
            "agent_id": "lead-qualification-agent",
            "status": "dialing",
        },
    )
    assert bad_status.status_code == 422
