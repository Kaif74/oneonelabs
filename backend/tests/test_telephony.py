from fastapi.testclient import TestClient


def test_list_numbers_carriers_and_stats(client: TestClient) -> None:
    listing = client.get("/api/v1/telephony/numbers")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 4
    assert [item["id"] for item in body["items"]] == ["pn_01", "pn_02", "pn_03", "pn_04"]

    front_desk = body["items"][0]
    assert front_desk["number"] == "+1 (415) 555-0138"
    assert front_desk["agent_name"] == "Hotel Reservation Agent"
    assert front_desk["monthly_cost"] == 1.15
    assert front_desk["inbound"] == 312
    assert "sip_secret" not in front_desk

    sip = body["items"][3]
    assert sip["provider"] == "SIP trunk"
    assert sip["has_sip_secret"] is True
    assert sip["sip_uri"] == "sip:innl-hotel-main@voice.oneone.local"
    assert sip["carrier_config"]["trunk"] == "innl-hotel-main"

    filtered = client.get(
        "/api/v1/telephony/numbers", params={"provider": "SIP trunk"}
    ).json()
    assert filtered["total"] == 1

    paused = client.get("/api/v1/telephony/numbers", params={"status": "paused"}).json()
    assert paused["total"] == 1
    assert paused["items"][0]["id"] == "pn_03"

    hotel = client.get(
        "/api/v1/telephony/numbers",
        params={"agent_id": "hotel-reservation-agent"},
    ).json()
    assert hotel["total"] == 2

    search = client.get("/api/v1/telephony/numbers", params={"q": "london"}).json()
    assert search["total"] == 1

    carriers = client.get("/api/v1/telephony/carriers")
    assert carriers.status_code == 200
    carrier_items = {item["provider"]: item for item in carriers.json()["items"]}
    assert carrier_items["Twilio"]["mode"] == "unconfigured"
    assert carrier_items["Twilio"]["connected"] is False
    assert carrier_items["Twilio"]["numbers"] == 2
    assert carrier_items["Telnyx"]["mode"] == "unconfigured"
    assert carrier_items["SIP trunk"]["mode"] == "live"
    assert carrier_items["SIP trunk"]["connected"] is True

    stats = client.get("/api/v1/telephony/stats")
    assert stats.status_code == 200
    stats_body = stats.json()
    assert stats_body["numbers"] == 4
    assert stats_body["active"] == 3
    assert stats_body["paused"] == 1
    assert stats_body["inbound_7d"] == 620
    assert stats_body["outbound_7d"] == 2
    assert stats_body["calls_logged"] == 8
    assert stats_body["connect_rate"] == 62.5
    assert stats_body["avg_duration_sec"] == 94.0
    assert stats_body["total_cost"] == 0.63


def test_create_update_assign_and_release(client: TestClient) -> None:
    payload = {
        "id": "pn_test",
        "number": "+1 (212) 555-0101",
        "label": "QA line",
        "provider": "Twilio",
        "region": "New York, US",
        "agent_id": "hotel-reservation-agent",
        "status": "active",
    }
    created = client.post("/api/v1/telephony/numbers", json=payload)
    assert created.status_code == 201
    body = created.json()
    assert body["id"] == "pn_test"
    assert body["monthly_cost"] == 1.15
    assert body["agent_name"] == "Hotel Reservation Agent"
    assert body["carrier_config"] == {}

    duplicate = client.post("/api/v1/telephony/numbers", json={**payload, "id": "pn_other"})
    assert duplicate.status_code == 409

    no_agent = client.post(
        "/api/v1/telephony/numbers",
        json={
            "number": "+1 (212) 555-0102",
            "label": "Unknown agent",
            "agent_id": "missing-agent",
        },
    )
    assert no_agent.status_code == 422

    no_sip = client.post(
        "/api/v1/telephony/numbers",
        json={
            "number": "qa-sip-trunk",
            "label": "QA trunk",
            "provider": "SIP trunk",
        },
    )
    assert no_sip.status_code == 422

    assigned = client.put(
        "/api/v1/telephony/numbers/pn_test/agent",
        json={"agent_id": "lead-qualification-agent"},
    )
    assert assigned.status_code == 200
    assert assigned.json()["agent_name"] == "Lead Qualification Agent"

    unassigned = client.put(
        "/api/v1/telephony/numbers/pn_test/agent", json={"agent_id": None}
    )
    assert unassigned.status_code == 200
    assert unassigned.json()["agent_id"] is None

    updated = client.patch(
        "/api/v1/telephony/numbers/pn_test",
        json={
            "label": "QA line paused",
            "status": "paused",
            "carrier_config": {"api_key": "super-secret", "region_code": "US"},
        },
    )
    assert updated.status_code == 200
    updated_body = updated.json()
    assert updated_body["label"] == "QA line paused"
    assert updated_body["status"] == "paused"
    assert updated_body["carrier_config"]["api_key"] == "••••"
    assert updated_body["carrier_config"]["region_code"] == "US"

    missing_sip = client.patch(
        "/api/v1/telephony/numbers/pn_test", json={"provider": "SIP trunk"}
    )
    assert missing_sip.status_code == 422

    sip_number = client.patch(
        "/api/v1/telephony/numbers/pn_test",
        json={
            "provider": "SIP trunk",
            "sip_uri": "sip:qa@voice.oneone.local",
            "sip_username": "qa",
            "sip_secret": "secret",
        },
    )
    assert sip_number.status_code == 200
    assert sip_number.json()["has_sip_secret"] is True
    assert "sip_secret" not in sip_number.json()

    deleted = client.delete("/api/v1/telephony/numbers/pn_test")
    assert deleted.status_code == 204
    assert client.get("/api/v1/telephony/numbers/pn_test").status_code == 404


def test_call_log_filters_and_inbound_counter(client: TestClient) -> None:
    before = client.get("/api/v1/telephony/numbers/pn_01").json()

    created = client.post(
        "/api/v1/telephony/calls",
        json={
            "phone_number_id": "pn_01",
            "direction": "inbound",
            "from_number": "+1 (415) 555-0166",
            "status": "completed",
            "outcome": "Booked",
            "sentiment": "positive",
            "duration_sec": 60,
            "cost": 0.05,
            "summary": "Guest booked a double queen room.",
            "conversation_id": "conv_8f2a1",
        },
    )
    assert created.status_code == 201
    call = created.json()
    assert call["agent_name"] == "Hotel Reservation Agent"
    assert call["phone_number"] == "+1 (415) 555-0138"
    assert call["to_number"] == "+1 (415) 555-0138"
    assert call["ended_at"] is not None

    after = client.get("/api/v1/telephony/numbers/pn_01").json()
    assert after["inbound"] == before["inbound"] + 1

    calls = client.get(
        "/api/v1/telephony/calls",
        params={"phone_number_id": "pn_01", "direction": "inbound", "status": "completed"},
    )
    assert calls.status_code == 200
    assert calls.json()["total"] == 3

    search = client.get("/api/v1/telephony/calls", params={"q": "authentication"}).json()
    assert search["total"] == 1
    assert search["items"][0]["outcome"] == "Failed"

def test_test_call_requires_a_configured_carrier(client: TestClient) -> None:
    response = client.post(
        "/api/v1/telephony/numbers/pn_02/test-call",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert response.status_code == 409
    assert "Telnyx is not configured" in response.json()["detail"]


def test_test_call_places_a_real_carrier_request(client: TestClient, monkeypatch) -> None:
    from app.carrier import DialResult

    monkeypatch.setattr(
        "app.api.routes.telephony.place_outbound_call",
        lambda number, to_number, agent_id=None, credentials=None, call_id=None: DialResult(
            provider_call_id="CA_telephony_test",
            from_number=number.number,
            to_number=to_number,
        ),
    )
    test_call = client.post(
        "/api/v1/telephony/numbers/pn_02/test-call",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert test_call.status_code == 201
    body = test_call.json()
    assert body["direction"] == "outbound"
    assert body["status"] == "in_progress"
    assert body["outcome"] == "Dialing"
    assert body["to_number"] == "+1 (415) 555-0123"
    assert body["provider_call_id"] == "CA_telephony_test"
    assert body["agent_name"] == "Lead Qualification Agent"

    outbound = client.get(
        "/api/v1/telephony/calls",
        params={"phone_number_id": "pn_02", "direction": "outbound"},
    ).json()
    assert outbound["total"] == 2

    dnc = client.post(
        "/api/v1/telephony/numbers/pn_02/test-call",
        json={"to_number": "+1 (646) 555-0121"},
    )
    assert dnc.status_code == 409
    assert "do-not-call" in dnc.json()["detail"].lower()

    unknown_number = client.post(
        "/api/v1/telephony/calls",
        json={"phone_number_id": "pn_missing", "direction": "inbound"},
    )
    assert unknown_number.status_code == 404

    unknown_conversation = client.post(
        "/api/v1/telephony/calls",
        json={
            "phone_number_id": "pn_01",
            "direction": "outbound",
            "conversation_id": "conv_missing",
        },
    )
    assert unknown_conversation.status_code == 422


def test_individual_dial_rechecks_license_before_carrier(client: TestClient, monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    called = {"count": 0}

    def forbidden(*_args, **_kwargs):
        called["count"] += 1
        raise AssertionError("the carrier must not be contacted while unlicensed")

    monkeypatch.setattr("app.api.routes.telephony.place_outbound_call", forbidden)
    response = client.post(
        "/api/v1/telephony/numbers/pn_02/test-call",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "license_missing"
    assert called["count"] == 0


def test_release_removes_call_history(client: TestClient) -> None:
    created = client.post(
        "/api/v1/telephony/numbers",
        json={
            "id": "pn_release",
            "number": "+1 (415) 555-0199",
            "label": "Release me",
            "provider": "Telnyx",
            "status": "active",
        },
    )
    assert created.status_code == 201

    call = client.post(
        "/api/v1/telephony/calls",
        json={
            "phone_number_id": "pn_release",
            "direction": "inbound",
            "status": "completed",
        },
    )
    assert call.status_code == 201
    call_id = call.json()["id"]

    released = client.delete("/api/v1/telephony/numbers/pn_release")
    assert released.status_code == 204
    assert client.get(f"/api/v1/telephony/calls/{call_id}").status_code == 404
    assert (
        client.get(
            "/api/v1/telephony/calls", params={"phone_number_id": "pn_release"}
        ).json()["total"]
        == 0
    )
