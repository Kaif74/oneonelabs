from fastapi.testclient import TestClient


def test_list_channels_stats_and_filters(client: TestClient) -> None:
    listing = client.get("/api/v1/channels")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 5
    assert [item["id"] for item in body["items"]] == [
        "web",
        "phone",
        "whatsapp",
        "sms",
        "slack",
    ]

    web = body["items"][0]
    assert web["kind"] == "web"
    assert web["name"] == "Web widget"
    assert web["status"] == "live"
    assert web["agent_id"] == "support-triage-agent"
    assert web["agent_name"] == "Support Triage Agent"
    assert web["conversations_24h"] == 842
    assert web["first_response_ms"] == 900
    assert web["allowed_domains"] == ["oneone.dev", "app.oneone.dev"]

    whatsapp = body["items"][2]
    assert whatsapp["status"] == "setup"
    assert whatsapp["live_since"] is None

    live = client.get("/api/v1/channels", params={"status": "live"}).json()
    assert live["total"] == 2

    sms = client.get("/api/v1/channels", params={"kind": "sms"}).json()
    assert sms["total"] == 1
    assert sms["items"][0]["id"] == "sms"

    support = client.get(
        "/api/v1/channels", params={"agent_id": "support-triage-agent"}
    ).json()
    assert support["total"] == 3

    unassigned = client.get(
        "/api/v1/channels", params={"agent_id": "unassigned"}
    ).json()
    assert unassigned["total"] == 0

    search = client.get("/api/v1/channels", params={"q": "whatsapp"}).json()
    assert search["total"] == 1

    stats = client.get("/api/v1/channels/stats")
    assert stats.status_code == 200
    stats_body = stats.json()
    assert stats_body["total"] == 5
    assert stats_body["live"] == 2
    assert stats_body["setup"] == 2
    assert stats_body["paused"] == 1
    assert stats_body["conversations_24h"] == 1212
    assert stats_body["avg_first_response_ms"] == 1083.8


def test_create_update_and_delete_channel(client: TestClient) -> None:
    payload = {
        "id": "email_inbox",
        "kind": "email",
        "name": "Email",
        "description": "Reply to inbound email with a grounded agent.",
        "status": "setup",
        "agent_id": "support-triage-agent",
        "greeting": "Thanks for writing in.",
        "allowed_domains": [],
        "config": {"inbox": "support@oneone.dev"},
    }
    created = client.post("/api/v1/channels", json=payload)
    assert created.status_code == 201
    body = created.json()
    assert body["id"] == "email_inbox"
    assert body["agent_name"] == "Support Triage Agent"
    assert body["conversations_24h"] == 0
    assert body["uptime"] == 0

    duplicate = client.post("/api/v1/channels", json=payload)
    assert duplicate.status_code == 409

    detail = client.get("/api/v1/channels/email_inbox")
    assert detail.status_code == 200
    assert detail.json()["config"]["inbox"] == "support@oneone.dev"

    updated = client.patch(
        "/api/v1/channels/email_inbox",
        json={
            "name": "Email support",
            "greeting": "Hi, thanks for reaching out.",
        },
    )
    assert updated.status_code == 200
    updated_body = updated.json()
    assert updated_body["status"] == "setup"
    assert updated_body["name"] == "Email support"
    assert updated_body["greeting"] == "Hi, thanks for reaching out."

    unassigned = client.patch(
        "/api/v1/channels/email_inbox", json={"agent_id": None}
    )
    assert unassigned.status_code == 200
    assert unassigned.json()["agent_id"] is None
    assert unassigned.json()["agent_name"] is None

    stats = client.get("/api/v1/channels/stats").json()
    assert stats["total"] == 6
    assert stats["live"] == 2

    deleted = client.delete("/api/v1/channels/email_inbox")
    assert deleted.status_code == 204
    assert client.get("/api/v1/channels/email_inbox").status_code == 404


def test_only_transport_backed_channels_can_go_live(client: TestClient) -> None:
    email = client.post(
        "/api/v1/channels",
        json={
            "id": "email_live",
            "kind": "email",
            "name": "Email live",
            "status": "live",
            "agent_id": "support-triage-agent",
        },
    )
    assert email.status_code == 409
    assert "connector" in email.json()["detail"]

    web_without_agent = client.post(
        "/api/v1/channels",
        json={
            "id": "web_no_agent",
            "kind": "web",
            "name": "Web without agent",
            "status": "live",
        },
    )
    assert web_without_agent.status_code == 422
    assert "agent" in web_without_agent.json()["detail"].lower()

    web = client.post(
        "/api/v1/channels",
        json={
            "id": "web_embed",
            "kind": "web",
            "name": "Docs widget",
            "status": "setup",
            "agent_id": "support-triage-agent",
        },
    )
    assert web.status_code == 201
    assert web.json()["live_since"] is None

    no_domains = client.patch(
        "/api/v1/channels/web_embed", json={"status": "live"}
    )
    assert no_domains.status_code == 422
    assert "allowed domain" in no_domains.json()["detail"].lower()

    live = client.patch(
        "/api/v1/channels/web_embed",
        json={"status": "live", "allowed_domains": ["docs.example.com"]},
    )
    assert live.status_code == 200
    assert live.json()["status"] == "live"
    assert live.json()["live_since"] is not None

    blocked = client.patch("/api/v1/channels/sms", json={"status": "live"})
    assert blocked.status_code == 409
    assert "connector" in blocked.json()["detail"]

    web_to_email = client.patch(
        "/api/v1/channels/web_embed", json={"kind": "email"}
    )
    assert web_to_email.status_code == 409


def test_channel_validation(client: TestClient) -> None:
    unknown_agent = client.post(
        "/api/v1/channels",
        json={
            "kind": "web",
            "name": "Bad channel",
            "agent_id": "missing-agent",
        },
    )
    assert unknown_agent.status_code == 422
    assert "Unknown agent id" in unknown_agent.json()["detail"]

    bad_agent_update = client.patch(
        "/api/v1/channels/web", json={"agent_id": "missing-agent"}
    )
    assert bad_agent_update.status_code == 422

    missing = client.get("/api/v1/channels/missing")
    assert missing.status_code == 404

    bad_kind = client.post(
        "/api/v1/channels",
        json={"kind": "carrier-pigeon", "name": "Nope"},
    )
    assert bad_kind.status_code == 422
