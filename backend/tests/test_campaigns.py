from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.campaign_dispatch import process_job, sync_attempt_for_call
from app.carrier import DialResult
from app.models import Call, CampaignDispatchJob, DoNotCallEntry, OutboundCampaign
from tests.conftest import DEMO_WORKSPACE_ID
from tests.test_licensing import (
    _install_entitlement,
)


@pytest.fixture()
def license_service(request):
    """Reuse the signed-entitlement fixture from the licensing suite."""

    return request.getfixturevalue("licensing")


FIXED_NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)


def _patch_clock(monkeypatch, *, hour: int = 10) -> None:
    """Pin dispatch time so window, leases and eligible_at agree in tests."""

    now = FIXED_NOW.replace(hour=hour)
    monkeypatch.setattr("app.campaign_dispatch.utcnow", lambda: now)
    monkeypatch.setattr(
        "app.campaign_dispatch._current_hour", lambda session, value: hour
    )


def _patch_worker(monkeypatch, *, dialed: list[str] | None = None, hour: int = 10) -> None:
    """Keep dispatch deterministic: no broker and a fake carrier."""

    _patch_clock(monkeypatch, hour=hour)
    monkeypatch.setattr("app.campaign_dispatch._publish", lambda *args: True)
    seen = dialed if dialed is not None else []

    def fake_dial(prepared):
        seen.append(prepared.call.to_number)
        return DialResult(
            provider_call_id=f"CA_test_{len(seen)}",
            from_number=prepared.number.number,
            to_number=prepared.call.to_number,
        )

    monkeypatch.setattr("app.campaign_dispatch.dial_prepared_call", fake_dial)


def _drain(
    engine, monkeypatch, *, dialed: list[str] | None = None, hour: int = 10
) -> list[dict]:
    _patch_worker(monkeypatch, dialed=dialed, hour=hour)
    with Session(engine) as session:
        jobs = session.exec(
            select(CampaignDispatchJob).where(
                CampaignDispatchJob.workspace_id == DEMO_WORKSPACE_ID,
                CampaignDispatchJob.status.in_(("queued", "claimed")),
            )
        ).all()
        job_ids = [job.id for job in jobs]
    results = []
    for job_id in job_ids:
        results.append(
            process_job(
                job_id,
                DEMO_WORKSPACE_ID,
                engine=engine,
                now=FIXED_NOW.replace(hour=hour),
                publish=lambda *_: True,
            )
        )
    return results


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
    assert first["connected"] == 0
    assert first["connect_rate"] == 0
    assert first["meetings_booked"] == 0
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
    assert stats_body["reached"] == 0
    assert stats_body["avg_connect_rate"] == 0
    assert stats_body["meetings_booked"] == 0
    assert stats_body["dnc_entries"] == 4


def test_campaign_stats_include_the_current_workspace_timezone(client: TestClient) -> None:
    updated = client.patch("/api/v1/auth/workspace", json={"timezone": "America/New_York"})
    assert updated.status_code == 200, updated.text

    stats = client.get("/api/v1/campaigns/stats")
    assert stats.status_code == 200, stats.text
    assert stats.json()["workspace_timezone"] == "America/New_York"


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


def test_duplicate_campaign_starts_with_no_contacts(client: TestClient) -> None:
    campaign_path = "/api/v1/campaigns"
    source_path = f"{campaign_path}/camp_04"
    imported = client.post(
        f"{source_path}/contacts",
        json={
            "contacts": [
                {"phone": "+1 202-555-0101", "name": "Fixture One"},
                {"phone": "+1 202-555-0102", "name": "Fixture Two"},
            ]
        },
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["total"] == 2
    source = client.get(source_path).json()
    source_audience = client.get(f"{source_path}/contacts").json()
    old_stats = client.get(f"{campaign_path}/stats").json()
    assert source["contacts"] == source_audience["total"] == 2

    response = client.post(f"{source_path}/duplicate")
    assert response.status_code == 201, response.text
    copy = response.json()
    copy_path = f"{campaign_path}/{copy['id']}"
    assert copy["id"] != source["id"]
    assert copy["status"] == "draft"
    assert copy["contacts"] == copy["completed"] == 0
    assert copy["start_date"] is None
    for setting in (
        "agent_id", "calling_window_start", "calling_window_end",
        "max_attempts", "retry_delays_minutes",
    ):
        assert copy[setting] == source[setting]

    reloaded = client.get(copy_path).json()
    copied_audience = client.get(f"{copy_path}/contacts").json()
    assert reloaded["contacts"] == copied_audience["total"] == 0
    assert copied_audience["items"] == []
    listing = client.get(campaign_path, params={"q": copy["name"]}).json()
    assert [(item["id"], item["contacts"]) for item in listing["items"]] == [
        (copy["id"], 0)
    ]
    new_stats = client.get(f"{campaign_path}/stats").json()
    assert new_stats["total"] == old_stats["total"] + 1
    assert new_stats["contacts"] == old_stats["contacts"]
    dispatch = client.get(f"{copy_path}/dispatch").json()
    assert dispatch["jobs"] == dispatch["attempts"] == []
    assert client.get(source_path).json() == source
    assert client.get(f"{source_path}/contacts").json() == source_audience


def test_campaign_dial_logs_call_and_updates_progress(
    client: TestClient, engine, monkeypatch
) -> None:
    _patch_clock(monkeypatch)
    missing_number = client.post("/api/v1/campaigns/camp_01/dial", json={})
    assert missing_number.status_code == 422

    accepted = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (415) 555-0123"},
        headers={"Idempotency-Key": "dial-progress-1"},
    )
    assert accepted.status_code == 202, accepted.text
    body = accepted.json()
    assert body["action"] == "dial"
    assert body["enqueued"] == 1
    assert body["campaign"]["completed"] == 268

    dialed: list[str] = []
    results = _drain(engine, monkeypatch, dialed=dialed)
    assert results
    assert dialed == ["4155550123"]

    with Session(engine) as session:
        call = session.exec(
            select(Call).where(Call.to_number == "4155550123")
        ).one()
        campaign = client.get("/api/v1/campaigns/camp_01").json()

    assert campaign["completed"] == 269
    assert campaign["status"] == "running"
    assert call.status == "in_progress"
    assert call.outcome == "Dialing"
    assert call.agent_id == "lead-qualification-agent"
    assert call.campaign_id == "camp_01"
    assert call.campaign_attempt_id is not None
    assert call.admission_checked_at is not None
    assert call.admission_entitlement_id is None

    calls = client.get("/api/v1/campaigns/camp_01/calls")
    assert calls.status_code == 200
    assert calls.json()["total"] == 1
    assert calls.json()["items"][0]["id"] == call.id

    replay = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (415) 555-0123"},
        headers={"Idempotency-Key": "dial-progress-1"},
    )
    assert replay.status_code == 202
    assert replay.json()["replayed"] is True
    assert replay.json()["run_id"] == body["run_id"]

    not_running = client.post(
        "/api/v1/campaigns/camp_04/dial",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert not_running.status_code == 409
    assert not_running.json()["detail"]["code"] == "campaign_not_running"


def test_campaign_dial_requires_consent_and_dnc(
    client: TestClient, engine
) -> None:
    client.patch(
        "/api/v1/campaigns/camp_01",
        json={"consent_confirmed": False, "consent_source": "Previous opt-in"},
    )
    blocked = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "consent_withdrawn"

    client.patch(
        "/api/v1/campaigns/camp_01",
        json={"consent_confirmed": True, "consent_source": "Web form"},
    )
    dnc = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (646) 555-0121"},
    )
    assert dnc.status_code == 409
    assert dnc.json()["detail"]["code"] == "dnc"

    with Session(engine) as session:
        assert session.exec(select(CampaignDispatchJob)).all() == []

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
    assert entry["phone"] == "7185550110"

    for variant in ("+1 (718) 555-0110", "1 718 555 0110", "718.555.0110"):
        duplicate = client.post(
            "/api/v1/campaigns/dnc",
            json={"phone": variant, "reason": "Attempted replacement"},
        )
        assert duplicate.status_code == 409
    matching = client.get("/api/v1/campaigns/dnc", params={"q": "+1 (718) 555-0110"})
    assert matching.status_code == 200
    assert matching.json()["items"] == [entry]

    stats = client.get("/api/v1/campaigns/stats").json()
    assert stats["dnc_entries"] == 5

    deleted = client.delete(f"/api/v1/campaigns/dnc/{entry['id']}")
    assert deleted.status_code == 204
    assert client.get("/api/v1/campaigns/dnc").json()["total"] == 4


def test_dnc_preserves_legacy_entries_and_rejects_format_variants(
    client: TestClient, engine
) -> None:
    forms = ("+1 (718) 555-0191", "718.555.0191")
    with Session(engine) as session:
        session.add_all([
            DoNotCallEntry(workspace_id=DEMO_WORKSPACE_ID, phone=phone, reason=f"Legacy {index}")
            for index, phone in enumerate(forms)
        ])
        session.commit()

    before = client.get("/api/v1/campaigns/dnc").json()
    duplicate = client.post("/api/v1/campaigns/dnc", json={"phone": "17185550191"})
    assert duplicate.status_code == 409
    after = client.get("/api/v1/campaigns/dnc").json()
    assert after == before
    legacy_phones = {row["phone"] for row in after["items"] if row["reason"].startswith("Legacy ")}
    assert legacy_phones == set(forms)


def test_dnc_unique_constraint_rejects_conflict_after_precheck(
    client: TestClient, monkeypatch
) -> None:
    path = "/api/v1/campaigns/dnc"
    created = client.post(path, json={"phone": "+1 (718) 555-0192"})
    assert created.status_code == 201
    # Model a competing commit between the precheck and the insert.
    monkeypatch.setattr("app.api.routes.campaigns.is_on_dnc", lambda *_: False)
    raced = client.post(path, json={"phone": "718.555.0192"})
    assert raced.status_code == 409
    listed = client.get(path, params={"q": "7185550192"}).json()
    assert listed["items"] == [created.json()]


def test_dnc_normalized_entries_are_workspace_local(client: TestClient) -> None:
    original = client.get("/api/v1/auth/me").json()["workspace"]["id"]
    path = "/api/v1/campaigns/dnc"
    number = "7185550193"
    first = client.post(path, json={"phone": "+1 (718) 555-0193"})
    assert first.status_code == 201

    separate = client.post("/api/v1/auth/workspaces", json={"name": "Fictional DNC workspace"})
    assert separate.status_code == 201
    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": separate.json()["id"]})
    assert switched.status_code == 200
    assert client.get(path, params={"q": number}).json()["total"] == 0
    second = client.post(path, json={"phone": "718.555.0193"})
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]
    assert second.json()["phone"] == number

    assert client.post("/api/v1/auth/workspace", json={"workspace_id": original}).status_code == 200
    assert client.get(path, params={"q": number}).json()["items"] == [first.json()]


def test_dnc_rejects_an_entry_without_digits(client: TestClient) -> None:
    path = "/api/v1/campaigns/dnc"
    before = client.get(path).json()["total"]
    created = client.post(path, json={"phone": "+---"})
    assert created.status_code == 422
    assert client.get(path).json()["total"] == before


def test_campaign_contact_import_json(client: TestClient) -> None:
    imported = client.post(
        "/api/v1/campaigns/camp_01/contacts",
        json={
            "contacts": [
                {"phone": "+1 (415) 555-0100", "name": "Ada Lovelace"},
                {"phone": "415-555-0100", "name": "Duplicate Ada"},
                {"phone": "+1 (212) 555-0148", "name": "On DNC"},
                {"phone": "12345", "name": "Invalid"},
                {"phone": "+1 (646) 555-0111"},
            ]
        },
    )
    assert imported.status_code == 201, imported.text
    result = imported.json()
    assert result["imported"] == 3
    assert result["skipped"] == 1
    assert result["invalid"] == 1
    assert result["dnc"] == 1
    assert result["total"] == 3

    listing = client.get("/api/v1/campaigns/camp_01/contacts")
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] == 3
    assert [item["phone"] for item in body["items"]] == [
        "4155550100",
        "2125550148",
        "6465550111",
    ]
    assert body["items"][0]["name"] == "Ada Lovelace"
    assert body["items"][0]["status"] == "pending"
    assert body["items"][1]["status"] == "dnc"

    campaign = client.get("/api/v1/campaigns/camp_01").json()
    assert campaign["contacts"] == 3
    assert campaign["completed"] == 0

    dnc_only = client.get(
        "/api/v1/campaigns/camp_01/contacts", params={"status": "dnc"}
    ).json()
    assert dnc_only["total"] == 1

    contact_id = body["items"][2]["id"]
    removed = client.delete(f"/api/v1/campaigns/camp_01/contacts/{contact_id}")
    assert removed.status_code == 204
    assert client.get("/api/v1/campaigns/camp_01/contacts").json()["total"] == 2
    assert client.get("/api/v1/campaigns/camp_01").json()["contacts"] == 2


def test_campaign_contact_import_csv(client: TestClient) -> None:
    imported = client.post(
        "/api/v1/campaigns/camp_01/contacts/import",
        files={
            "file": (
                "contacts.csv",
                (
                    b"phone,full_name\n"
                    b"+1 (415) 555-0200,Grace Hopper\n"
                    b"+1 (415) 555-0177,Regulatory DNC\n"
                    b"not-a-phone,Broken Row\n"
                ),
                "text/csv",
            )
        },
    )
    assert imported.status_code == 201, imported.text
    result = imported.json()
    assert result["imported"] == 2
    assert result["dnc"] == 1
    assert result["invalid"] == 1
    assert result["total"] == 2

    listing = client.get("/api/v1/campaigns/camp_01/contacts").json()
    by_phone = {item["phone"]: item for item in listing["items"]}
    assert by_phone["4155550200"]["name"] == "Grace Hopper"
    assert by_phone["4155550200"]["status"] == "pending"
    assert by_phone["4155550177"]["status"] == "dnc"

    missing_header = client.post(
        "/api/v1/campaigns/camp_01/contacts/import",
        files={"file": ("contacts.csv", b"email\nada@example.com\n", "text/csv")},
    )
    assert missing_header.status_code == 422
    assert "phone, number, or to_number" in missing_header.json()["detail"]

    empty = client.post(
        "/api/v1/campaigns/camp_01/contacts/import",
        files={"file": ("contacts.csv", b"phone\n", "text/csv")},
    )
    assert empty.status_code == 422


def test_campaign_run_dials_eligible_contacts(client: TestClient, engine, monkeypatch) -> None:
    _patch_clock(monkeypatch)
    client.post(
        "/api/v1/campaigns/camp_01/contacts",
        json={
            "contacts": [
                {"phone": "+1 (415) 555-0300", "name": "First"},
                {"phone": "+1 (415) 555-0301", "name": "Second"},
                {"phone": "+1 (415) 555-0399", "name": "Added to DNC later"},
            ]
        },
    )
    # Added to the list after import: the worker must re-check before dialing.
    client.post(
        "/api/v1/campaigns/dnc",
        json={"phone": "+1 (415) 555-0399", "reason": "Requested removal"},
    )

    run = client.post("/api/v1/campaigns/camp_01/run", json={"limit": 5})
    assert run.status_code == 202, run.text
    body = run.json()
    assert body["enqueued"] == 2
    assert body["skipped"] == 1
    assert body["skip_reasons"] == {"dnc": 1}

    dialed: list[str] = []
    results = _drain(engine, monkeypatch, dialed=dialed)
    assert sorted(dialed) == ["4155550300", "4155550301"], results
    assert all(result["status"] in {"accepted", "terminal"} for result in results)

    contacts = client.get("/api/v1/campaigns/camp_01/contacts").json()["items"]
    statuses = {contact["phone"]: contact["status"] for contact in contacts}
    assert statuses["4155550300"] == "dialed"
    assert statuses["4155550301"] == "dialed"
    assert statuses["4155550399"] == "dnc"

    dispatch = client.get("/api/v1/campaigns/camp_01/dispatch").json()
    assert dispatch["progress"]["queued"] == 0
    assert dispatch["progress"]["accepted"] == 2
    assert len(dispatch["attempts"]) == 2

    calls = client.get("/api/v1/campaigns/camp_01/calls").json()
    assert calls["total"] == 2


def test_campaign_run_enforces_window_consent_and_contacts(
    client: TestClient, engine, monkeypatch
) -> None:
    _patch_clock(monkeypatch, hour=10)
    no_contacts = client.post("/api/v1/campaigns/camp_01/run", json={"limit": 5})
    assert no_contacts.status_code == 409
    assert "Import contacts" in no_contacts.json()["detail"]["message"]

    client.post(
        "/api/v1/campaigns/camp_01/contacts",
        json={"contacts": [{"phone": "+1 (415) 555-0400"}]},
    )

    queued = client.post("/api/v1/campaigns/camp_01/run", json={"limit": 5})
    assert queued.status_code == 202
    assert queued.json()["enqueued"] == 1
    # Nothing is dialed synchronously. The job was enqueued inside the window,
    # then the worker runs after it closes and must requeue it for the next one.
    _patch_clock(monkeypatch, hour=23)
    results = _drain(engine, monkeypatch, hour=23)
    assert results
    assert results[0]["reason"] == "calling_window"
    assert client.get("/api/v1/campaigns/camp_01/calls").json()["total"] == 0

    _patch_clock(monkeypatch, hour=10)
    client.patch("/api/v1/campaigns/camp_01", json={"consent_confirmed": False})
    # A consent-only hold is visible and reversible, not a running campaign
    # with no dialable work. Its original delay stays in the database.
    client.post("/api/v1/campaigns/camp_01/pause")
    blocked = client.post("/api/v1/campaigns/camp_01/resume")
    assert blocked.status_code == 200
    assert blocked.json()["status"] == "paused"
    assert blocked.json()["pause_reason"] == "consent_required"
    assert client.post("/api/v1/campaigns/camp_01/resume").json()["status"] == "paused"
    details = client.get("/api/v1/campaigns/camp_01/dispatch").json()
    assert len(details["jobs"]) == 1
    original = details["jobs"][0]
    assert original["status"] == "blocked"
    assert original["pause_reason"] == "consent_withdrawn"

    client.patch(
        "/api/v1/campaigns/camp_01",
        json={"consent_confirmed": True, "consent_source": "Web form"},
    )
    assert client.post("/api/v1/campaigns/camp_01/resume").json()["status"] == "running"
    restored = client.get("/api/v1/campaigns/camp_01/dispatch").json()["jobs"]
    assert len(restored) == 1
    assert restored[0]["id"] == original["id"]
    assert restored[0]["eligible_at"] == original["eligible_at"]
    assert restored[0]["status"] == "queued"
    assert client.get("/api/v1/campaigns/camp_01/calls").json()["total"] == 0

    client.post("/api/v1/campaigns/camp_01/pause")
    paused = client.post("/api/v1/campaigns/camp_01/run", json={"limit": 5})
    assert paused.status_code == 409
    assert "must be running" in paused.json()["detail"]["message"]


def test_campaign_run_stops_at_max_attempts(client: TestClient, engine, monkeypatch) -> None:
    _patch_clock(monkeypatch)
    client.post(
        "/api/v1/campaigns/camp_01/contacts",
        json={"contacts": [{"phone": "+1 (415) 555-0500", "name": "Once"}]},
    )
    client.patch("/api/v1/campaigns/camp_01", json={"max_attempts": 1})

    first = client.post("/api/v1/campaigns/camp_01/run", json={"limit": 5})
    assert first.status_code == 202
    assert first.json()["enqueued"] == 1
    _drain(engine, monkeypatch)

    contacts = client.get("/api/v1/campaigns/camp_01/contacts").json()["items"]
    assert contacts[0]["status"] == "dialed"
    assert contacts[0]["attempts"] == 1

    # A terminal carrier outcome exhausts the single allowed attempt.
    with Session(engine) as session:
        call = session.exec(
            select(Call).where(Call.to_number == "4155550500")
        ).one()
        call.status = "completed"
        call.outcome = "No answer"
        call.last_carrier_event_at = FIXED_NOW
        session.add(call)
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()

    contacts = client.get("/api/v1/campaigns/camp_01/contacts").json()["items"]
    assert contacts[0]["status"] == "completed"
    assert contacts[0]["attempts"] == 1

    second = client.post("/api/v1/campaigns/camp_01/run", json={"limit": 5})
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "campaign_not_running"
    assert client.get("/api/v1/campaigns/camp_01").json()["status"] == "completed"


def test_last_in_flight_terminal_callback_completes_a_paused_campaign(
    client: TestClient, engine, monkeypatch,
) -> None:
    _patch_clock(monkeypatch)
    url = "/api/v1/campaigns/camp_01"
    assert client.post(
        f"{url}/contacts", json={"contacts": [{"phone": "4155550519", "name": "Last"}]},
    ).status_code == 201
    assert client.post(f"{url}/run", json={"limit": 1}).status_code == 202
    assert _drain(engine, monkeypatch)[0]["status"] == "accepted"
    assert client.post(f"{url}/pause").json()["status"] == "paused"

    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.to_number == "4155550519")).one()
        call.status = "completed"
        call.outcome = "Connected"
        session.add(call)
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()

    assert client.get(url).json()["status"] == "completed"
    assert client.post(f"{url}/resume").status_code == 409
    assert client.get(f"{url}/calls").json()["total"] == 1


@pytest.mark.parametrize(
    ("pause_before_callback", "resume_with_patch", "legacy_cancelled"),
    [(False, False, False), (True, True, False), (False, False, True)],
)
def test_campaign_pause_resume_preserves_retry_after_all_contacts_attempted(
    client: TestClient, engine, monkeypatch,
    pause_before_callback, resume_with_patch, legacy_cancelled,
) -> None:
    _patch_clock(monkeypatch)
    monkeypatch.setattr("app.api.routes.campaigns.utcnow", lambda: FIXED_NOW)
    campaign_url = "/api/v1/campaigns/camp_01"
    imported = client.post(
        f"{campaign_url}/contacts",
        json={"contacts": [{"phone": "4155550520", "name": "Retry"}]},
    )
    assert imported.status_code == 201
    assert client.patch(
        campaign_url, json={"max_attempts": 2, "retry_delays_minutes": [30]}
    ).status_code == 200
    enqueued = client.post(f"{campaign_url}/run", json={"limit": 1})
    assert enqueued.status_code == 202
    dialed: list[str] = []
    assert _drain(engine, monkeypatch, dialed=dialed)[0]["status"] == "accepted"

    assert client.patch(campaign_url, json={"name": "Still running"}).json()["status"] == "running"
    assert client.patch(campaign_url, json={"status": "completed"}).status_code == 409
    if pause_before_callback:
        assert client.patch(campaign_url, json={"status": "paused"}).json()["status"] == "paused"

    due = FIXED_NOW + timedelta(minutes=30)
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.to_number == "4155550520")).one()
        call.status = "completed"
        call.outcome = "No answer"
        call.last_carrier_event_at = FIXED_NOW
        session.add(call)
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()
        retry = session.exec(select(CampaignDispatchJob).where(
            CampaignDispatchJob.kind == "retry",
        )).one()
        retry_id = retry.id
        retry_run = retry.run_id
        assert retry.eligible_at.replace(tzinfo=UTC) == due
        assert retry.status == ("blocked" if pause_before_callback else "queued")
    if not pause_before_callback:
        response = client.post(f"{campaign_url}/pause")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "paused"

    with Session(engine) as session:
        retry = session.get(CampaignDispatchJob, retry_id)
        assert retry.status == "blocked"
        assert retry.eligible_at.replace(tzinfo=UTC) == due
        if legacy_cancelled:
            # Old manual pause cancelled the row and older PATCH could falsely
            # mark a campaign completed simply because every contact was tried.
            retry.status = "cancelled"
            campaign = session.get(OutboundCampaign, "camp_01")
            campaign.status = "completed"
            session.add(retry)
            session.add(campaign)
            session.commit()

    body = client.get(campaign_url).json()
    assert body["completed"] == body["contacts"] == 1
    resumed = (
        client.patch(campaign_url, json={"status": "running"})
        if resume_with_patch else client.post(f"{campaign_url}/resume")
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "running"
    assert client.post(f"{campaign_url}/resume").json()["status"] == "running"
    with Session(engine) as session:
        retry = session.exec(
            select(CampaignDispatchJob).where(CampaignDispatchJob.kind == "retry")
        ).one()
        assert (retry.id, retry.run_id, retry.status) == (retry_id, retry_run, "queued")
        assert retry.eligible_at.replace(tzinfo=UTC) == due

    early = process_job(
        retry_id, DEMO_WORKSPACE_ID, engine=engine,
        now=due - timedelta(seconds=1), publish=lambda *_: True,
    )
    assert early == {"status": "queued", "reason": "not_claimed"}
    assert dialed == ["4155550520"]
    later = process_job(retry_id, DEMO_WORKSPACE_ID, engine=engine, now=due)
    assert later["status"] == "accepted"
    assert dialed == ["4155550520", "4155550520"]
    with Session(engine) as session:
        call = session.exec(
            select(Call).where(Call.campaign_id == "camp_01", Call.status == "in_progress")
        ).one()
        call.status = "completed"
        call.outcome = "Connected"
        session.add(call)
        sync_attempt_for_call(session, call, received_at=due)
        session.commit()
    assert client.get(campaign_url).json()["status"] == "completed"
    assert client.post(f"{campaign_url}/resume").status_code == 409


@pytest.mark.parametrize("restore_before_callback", [False, True])
def test_mixed_campaign_pauses_when_only_consent_holds_remain(
    client: TestClient, engine, monkeypatch, restore_before_callback,
) -> None:
    _patch_clock(monkeypatch)
    monkeypatch.setattr("app.api.routes.campaigns.utcnow", lambda: FIXED_NOW)
    url = "/api/v1/campaigns/camp_01"
    held_phone, ready_phone = "4155550561", "4155550562"
    assert client.patch(
        url, json={"max_attempts": 2, "retry_delays_minutes": [1]},
    ).status_code == 200
    assert client.post(f"{url}/contacts", json={
        "contacts": [{"phone": held_phone}, {"phone": ready_phone}],
    }).status_code == 201
    held = next(
        item for item in client.get(f"{url}/contacts").json()["items"]
        if item["phone"] == held_phone
    )
    consent_url = f"{url}/contacts/{held['id']}/consent"
    assert client.post(f"{url}/run", json={"limit": 2}).json()["enqueued"] == 2
    assert client.post(f"{url}/pause").json()["status"] == "paused"
    assert client.post(consent_url, json={"consent_confirmed": False}).status_code == 200
    assert client.post(f"{url}/resume").json()["status"] == "running"
    jobs = client.get(f"{url}/dispatch").json()["jobs"]
    original = next(job for job in jobs if job["contact_id"] == held["id"])
    assert original["pause_reason"] == "consent_withdrawn"

    dialed: list[str] = []
    assert _drain(engine, monkeypatch, dialed=dialed)[0]["status"] == "accepted"
    assert dialed == [ready_phone]
    assert client.get(url).json()["status"] == "running"
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.to_number == ready_phone)).one()
        call.status = "completed"
        call.outcome = "No answer"
        session.add(call)
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()
        retry = session.exec(
            select(CampaignDispatchJob).where(CampaignDispatchJob.kind == "retry")
        ).one()
        retry_id = retry.id
    assert client.get(url).json()["status"] == "running"
    retry_due = FIXED_NOW + timedelta(minutes=1)
    assert process_job(
        retry_id, DEMO_WORKSPACE_ID, engine=engine, now=retry_due,
    )["status"] == "accepted"
    assert dialed == [ready_phone, ready_phone]

    if restore_before_callback:
        assert client.post(
            consent_url, json={"consent_confirmed": True, "consent_source": "New form"},
        ).status_code == 200

    with Session(engine) as session:
        call = session.exec(select(Call).where(
            Call.to_number == ready_phone, Call.status == "in_progress",
        )).one()
        call.status = "completed"
        call.outcome = "Connected"
        session.add(call)
        sync_attempt_for_call(session, call, received_at=retry_due)
        session.commit()

    after_callback = client.get(url).json()
    assert after_callback["status"] == "paused"
    assert after_callback["pause_reason"] == "consent_required"
    assert dialed == [ready_phone, ready_phone]
    if not restore_before_callback:
        assert client.post(f"{url}/resume").json()["status"] == "paused"
        assert client.post(
            consent_url, json={"consent_confirmed": True, "consent_source": "New form"},
        ).status_code == 200

    assert client.post(f"{url}/resume").json()["status"] == "running"
    assert client.post(f"{url}/resume").json()["status"] == "running"
    jobs = client.get(f"{url}/dispatch").json()["jobs"]
    resumed = next(job for job in jobs if job["contact_id"] == held["id"])
    assert resumed["status"] == "queued"
    assert resumed["id"] == original["id"]
    assert resumed["eligible_at"] == original["eligible_at"]
    assert _drain(engine, monkeypatch, dialed=dialed)[0]["status"] == "accepted"
    assert dialed == [ready_phone, ready_phone, held_phone]
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.to_number == held_phone)).one()
        call.status = "completed"
        call.outcome = "Connected"
        session.add(call)
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()

    assert client.get(url).json()["status"] == "completed"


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


def test_campaign_dispatch_pauses_and_resume_requires_license(
    client: TestClient, monkeypatch
) -> None:
    from app.core.config import get_settings

    created = client.post(
        "/api/v1/campaigns",
        json={
            "id": "camp_license",
            "name": "License gate",
            "agent_id": "lead-qualification-agent",
            "status": "running",
            "contacts": 5,
            "consent_confirmed": True,
            "consent_source": "Web form",
        },
    )
    assert created.status_code == 201
    assert created.json()["status"] == "running"
    assert created.json()["pause_reason"] == ""

    # Access expires: the next dispatch is blocked and the campaign is paused
    # with a persisted license reason.
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    blocked = client.post("/api/v1/campaigns/camp_license/run", json={})
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "license_missing"
    paused = client.get("/api/v1/campaigns/camp_license").json()
    assert paused["status"] == "paused"
    assert paused["pause_reason"] == "license"

    # Duplicate/retried blocked requests do not create calls or drift state.
    # The first block paused the campaign, so later retries are rejected as
    # not-running (409) rather than reaching the license check again.
    for _ in range(2):
        retry = client.post("/api/v1/campaigns/camp_license/run", json={})
        assert retry.status_code in {403, 409}
    retried = client.get("/api/v1/campaigns/camp_license").json()
    assert retried["status"] == "paused"
    assert retried["pause_reason"] == "license"
    assert retried["completed"] == 0

    # Starting an execution while unlicensed is refused, including via PATCH.
    assert client.post("/api/v1/campaigns/camp_license/resume").status_code == 403
    patched = client.patch(
        "/api/v1/campaigns/camp_license", json={"status": "running"}
    )
    assert patched.status_code == 403

    # "Renewal" restores admission but must not auto-resume the campaign.
    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "true")
    get_settings.cache_clear()
    still_paused = client.get("/api/v1/campaigns/camp_license").json()
    assert still_paused["status"] == "paused"
    assert still_paused["pause_reason"] == "license"

    resumed = client.post("/api/v1/campaigns/camp_license/resume")
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "running"
    assert resumed.json()["pause_reason"] == ""


def test_campaign_dial_persists_licensing_admission_evidence(
    client: TestClient, engine, license_service, monkeypatch
) -> None:
    # Outbound preparation rechecks admission with the licensing clock.
    monkeypatch.setattr("app.licensing.service._now_or_default", lambda now: now or FIXED_NOW)
    _install_entitlement(
        engine,
        license_service,
        base=FIXED_NOW - timedelta(hours=1),
        entitlement_id="ent_campaign",
    )
    _patch_clock(monkeypatch)
    accepted = client.post(
        "/api/v1/campaigns/camp_01/dial",
        json={"to_number": "+1 (415) 555-0123"},
    )
    assert accepted.status_code == 202, accepted.text
    _drain(engine, monkeypatch)

    with Session(engine) as session:
        stored = session.exec(
            select(Call).where(Call.to_number == "4155550123")
        ).one()
    assert stored.admission_entitlement_id == "ent_campaign"
    assert stored.admission_checked_at is not None


def test_delete_contact_cleans_up_dispatch_foreign_keys(client, engine, monkeypatch):
    from sqlalchemy import text

    from app.campaign_dispatch import enqueue_run
    from app.core.db import TenantSession
    from app.models import OutboundCampaign
    from tests.test_campaign_dispatch import FIXED_NOW, _patch_clock, _seed_campaign

    _patch_clock(monkeypatch)
    (contact_id,) = _seed_campaign(engine)
    with TenantSession(engine, workspace_id="ws_demo") as session:
        enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    with engine.connect() as connection:
        connection.execute(text("PRAGMA foreign_keys=ON"))
        connection.commit()
    try:
        response = client.delete(f"/api/v1/campaigns/camp_dispatch/contacts/{contact_id}")
        assert response.status_code == 204, response.text
    finally:
        with engine.connect() as connection:
            connection.execute(text("PRAGMA foreign_keys=OFF"))
            connection.commit()
