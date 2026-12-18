"""Mapped CSV commit keeps the existing contact safety checks and legacy upload."""

import json
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlmodel import Session
from starlette.formparsers import MultiPartParser

from app.auth import hash_password
from app.campaign_csv_review import CSV_REVIEW_TTL_SECONDS
from app.core.db import TenantSession
from app.models import DoNotCallEntry, OutboundCampaign, User, WorkspaceMember
from app.seed import DEMO_WORKSPACE_ID
from tests.conftest import ACME_WORKSPACE_ID, OWNER_EMAIL, TEST_PASSWORD
from tests.test_campaign_csv_preflight import _state
from tests.test_developer_api import bearer, create_key

COLS = json.dumps({"phone": "Dial target", "name": "Display name"})
CONTACTS = "/api/v1/campaigns/camp_mapped_fixture/contacts"
PREVIEW = f"{CONTACTS}/import/preview"
IMPORT = f"{CONTACTS}/import/mapped"
CSV = (
    b"phone,Dial target,Display name,Ignore\n"
    b"2025550162,+1 (202) 555-0102,Fictional opt-out,sensitive-unmapped-marker\n"
    b"2025550163,(202) 555-0103,Fictional already present,unused\n"
    b'2025550164,202-555-0104,"Fictional\nrecipient",unused\n'
    b"2025550165,2025550104,Fictional duplicate,unused\n"
    b"2025550166,2.025550105e9,Fictional invalid,unused\n"
    b"2025550167,2025550107,Fictional malformed,unused,extra\n"
)


def _prepare(client: TestClient) -> None:
    response = client.post(
        "/api/v1/campaigns",
        json={
            "id": "camp_mapped_fixture",
            "name": "Synthetic mapped CSV",
            "agent_id": "hotel-reservation-agent",
            "consent_confirmed": True,
            "consent_source": "Fictional approved list",
        },
    )
    assert response.status_code == 201, response.text


def _request(
    client: TestClient,
    route: str,
    *,
    confirm: str | None = None,
    receipt: str | None = None,
    review: bool = False,
    csv: bytes = CSV,
    columns: str = COLS,
    headers: dict[str, str] | None = None,
):
    data = {"mapping": columns}
    if confirm is not None:
        data["confirm"] = confirm
    if review:
        data["review"] = "true"
    if receipt is not None:
        data["review_receipt"] = receipt
    return client.post(
        route, data=data, files={"file": ("fixture.csv", csv, "text/csv")}, headers=headers
    )


def test_confirmation_without_a_trusted_review_receipt_cannot_import(
    client: TestClient, engine,
) -> None:
    _prepare(client)
    before = _state(engine)
    denied = _request(client, IMPORT, confirm="true")
    assert denied.status_code == 409
    assert _state(engine) == before


def test_mapped_import_checks_fresh_state_without_granting_consent_or_dispatching(
    client: TestClient, engine, monkeypatch,
) -> None:
    _prepare(client)

    def no_dispatch(*args, **kwargs):
        raise AssertionError("Import must never enqueue or call a carrier")

    monkeypatch.setattr("app.campaign_dispatch._publish", no_dispatch)
    monkeypatch.setattr("app.campaign_dispatch.dial_prepared_call", no_dispatch)
    original = _state(engine)
    preview = _request(client, PREVIEW, review=True)
    assert preview.status_code == 200, preview.text
    receipt = preview.json()["review_receipt"]
    assert isinstance(receipt, str) and receipt
    assert preview.json()["legacy_import_matches_mapping"] is False
    assert preview.json()["passes_contact_checks"] == 3
    assert preview.json()["invalid_rows"] == 2
    assert preview.json()["campaign_consent"] == "confirmed"
    assert _state(engine) == original
    assert _request(client, IMPORT, receipt=receipt).status_code == 422
    assert _request(client, IMPORT, confirm="false", receipt=receipt).status_code == 422
    assert _state(engine) == original

    # The preview is not permission to re-use old DNC, consent or duplicate decisions.
    assert client.post(
        "/api/v1/campaigns/dnc",
        json={"phone": "+1 (202) 555-0102", "reason": "Fictional opt-out"},
    ).status_code == 201
    assert client.post(
        CONTACTS, json={"contacts": [{"phone": "2025550103", "name": "Preserve original name"}]},
    ).status_code == 201
    assert client.patch(CONTACTS.removesuffix("/contacts"), json={
        "consent_confirmed": False,
    }).status_code == 200
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(DoNotCallEntry(phone="2025550104", reason="Other fictional workspace"))
        session.commit()
    existing = client.get(CONTACTS).json()["items"][0]
    withdrawn = client.post(f"{CONTACTS}/{existing['id']}/consent", json={
        "consent_confirmed": False,
    })
    assert withdrawn.status_code == 200, withdrawn.text
    before = _state(engine)

    response = _request(client, IMPORT, confirm="true", receipt=receipt)
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "imported": 2, "skipped": 2, "invalid": 2, "dnc": 1, "total": 3,
        "campaign_consent": "consent_withdrawn",
    }
    assert "sensitive-unmapped-marker" not in response.text
    persisted = {
        contact["phone"]: contact for contact in client.get(CONTACTS).json()["items"]
    }
    assert list(sorted(persisted)) == ["2025550102", "2025550103", "2025550104"]
    assert persisted["2025550102"]["status"] == "dnc"
    assert persisted["2025550103"]["name"] == "Preserve original name"
    assert persisted["2025550104"]["name"] == "Fictional\nrecipient"
    assert persisted["2025550104"]["status"] == "pending"
    assert persisted["2025550102"]["consent_confirmed"] is None
    assert persisted["2025550104"]["consent_confirmed"] is None
    assert persisted["2025550103"] == withdrawn.json()
    after = _state(engine)
    for key in before.keys() - {"CampaignContact", "OutboundCampaign"}:
        assert after[key] == before[key]
    campaign = client.get(CONTACTS.removesuffix("/contacts")).json()
    assert campaign["status"] == "draft"
    assert campaign["consent_confirmed"] is False
    assert campaign["start_date"] is None

    repeated = _request(
        client, IMPORT, confirm="true", receipt=receipt,
        columns=json.dumps({"phone": " DIAL target  ", "name": "DISPLAY name"}),
    )
    assert repeated.status_code == 201, repeated.text
    assert repeated.json()["imported"] == 0
    assert repeated.json()["total"] == 3
    # Legacy alias endpoint still supports its original form and response.
    legacy = client.post(
        f"{CONTACTS}/import",
        files={"file": (
            "legacy.csv", b"to_number,full_name\n2025550109,Legacy fixture\n", "text/csv"
        )},
    )
    assert legacy.status_code == 201, legacy.text
    assert legacy.json() == {"imported": 1, "skipped": 0, "invalid": 0, "dnc": 0, "total": 4}


def test_mapped_import_rejects_bad_mapping_credentials_and_other_workspaces(
    client: TestClient, viewer_client: TestClient, engine,
) -> None:
    _prepare(client)
    legacy = create_key(client, key_type="role", role="admin", name="Fixture legacy key")
    scoped = create_key(
        client, key_type="scoped", scopes=["campaigns:write"], name="Fixture scoped key"
    )
    initial = _state(engine)
    for actor, headers in [
        (viewer_client, None),
        (client, bearer(legacy["secret"])),
        (client, bearer(scoped["secret"])),
    ]:
        rejected = _request(actor, IMPORT, confirm="true", headers=headers)
        assert rejected.status_code == 403, rejected.text
    invalid = _request(
        client, IMPORT, confirm="true",
        columns='{"phone":"unknown private column","unsupported":"private value"}',
    )
    assert invalid.status_code == 422
    assert "unknown private column" not in invalid.text
    assert _state(engine) == initial
    assert client.post(
        "/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID}
    ).status_code == 200
    assert _request(client, IMPORT, confirm="true").status_code == 404
    assert _state(engine) == initial


def test_mapped_import_body_is_bounded_before_multipart_parsing(client: TestClient, monkeypatch):
    def reject_parse(*args, **kwargs):
        raise AssertionError("Oversized upload reached the multipart reader")

    monkeypatch.setattr(MultiPartParser, "parse", reject_parse)
    response = _request(client, IMPORT, confirm="true", csv=b"a" * 2_000_000)
    assert response.status_code == 413, response.text
    assert response.headers["cache-control"] == "no-store"


def test_mapped_import_rejects_tampered_bytes_columns_receipts_and_expiration(
    client: TestClient, engine, monkeypatch,
) -> None:
    _prepare(client)
    now = 1_900_000_000
    monkeypatch.setattr("app.campaign_csv_review.time", lambda: now)
    review = _request(client, PREVIEW, review=True)
    assert review.status_code == 200, review.text
    receipt = review.json()["review_receipt"]
    snapshot = _state(engine)
    wrong_tag = receipt[:-1] + ("0" if receipt[-1] != "0" else "1")
    for overrides in (
        {"receipt": wrong_tag},
        {"receipt": receipt.replace("csv2.", "csv1.", 1)},
        {"receipt": receipt, "csv": CSV.replace(b"Fictional opt-out", b"Originally not reviewed")},
        {"receipt": receipt, "columns": json.dumps({"phone": "phone", "name": "Display name"})},
        {"receipt": receipt, "csv": CSV.replace(b"\n", b"\r\n")},
    ):
        denied = _request(client, IMPORT, confirm="true", **overrides)
        assert denied.status_code == 409
        assert receipt not in denied.text and "Originally not reviewed" not in denied.text
    now += CSV_REVIEW_TTL_SECONDS
    assert _request(client, IMPORT, confirm="true", receipt=receipt).status_code == 409
    assert _state(engine) == snapshot


def test_receipt_cannot_be_reused_by_a_different_campaign_operator_or_session(
    client: TestClient, anonymous_client: TestClient, engine,
) -> None:
    _prepare(client)
    review = _request(client, PREVIEW, review=True)
    assert review.status_code == 200, review.text
    receipt = review.json()["review_receipt"]
    another = client.post("/api/v1/campaigns", json={
        "id": "camp_another_fixture", "name": "Second synthetic campaign",
        "agent_id": "hotel-reservation-agent",
    })
    assert another.status_code == 201, another.text

    # The same operator in a new session and a different operator in the same
    # workspace must each preview independently.
    assert anonymous_client.post("/api/v1/auth/login", json={
        "email": OWNER_EMAIL, "password": TEST_PASSWORD,
    }).status_code == 200
    assert _request(
        anonymous_client, IMPORT, confirm="true", receipt=receipt,
    ).status_code == 409
    with Session(engine) as session:
        session.add(User(
            id="csv_other_operator", email="csv-other@example.invalid",
            name="Fictional other operator", avatar_color="blue",
            password_hash=hash_password(TEST_PASSWORD),
        ))
        session.flush()
        session.add(WorkspaceMember(
            id="csv_other_membership", workspace_id=DEMO_WORKSPACE_ID,
            user_id="csv_other_operator", role="admin",
        ))
        session.commit()
    assert anonymous_client.post("/api/v1/auth/login", json={
        "email": "csv-other@example.invalid", "password": TEST_PASSWORD,
    }).status_code == 200
    before = _state(engine)
    assert _request(
        anonymous_client, IMPORT, confirm="true", receipt=receipt,
    ).status_code == 409
    assert _request(
        client, IMPORT.replace("camp_mapped_fixture", "camp_another_fixture"),
        confirm="true", receipt=receipt,
    ).status_code == 409
    assert _state(engine) == before

    switch = client.post("/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switch.status_code == 200, switch.text
    agent = client.post("/api/v1/agents", json={"name": "Fictional different workspace"})
    assert agent.status_code == 201, agent.text
    another_workspace = client.post("/api/v1/campaigns", json={
        "id": "camp_other_workspace", "name": "Fictional different workspace",
        "agent_id": agent.json()["id"],
    })
    assert another_workspace.status_code == 201, another_workspace.text
    before = _state(engine)
    denied = _request(
        client, IMPORT.replace("camp_mapped_fixture", "camp_other_workspace"),
        confirm="true", receipt=receipt,
    )
    assert denied.status_code == 409
    assert _state(engine) == before


def test_read_only_preview_still_works_without_a_review_signing_key(
    client: TestClient, engine, monkeypatch,
) -> None:
    from app import campaign_csv_review

    _prepare(client)
    no_key = campaign_csv_review.get_settings().model_copy(update={"secret_key": ""})
    monkeypatch.setattr(campaign_csv_review, "get_settings", lambda: no_key)
    before = _state(engine)
    plain = _request(client, PREVIEW, review=True)
    assert plain.status_code == 200, plain.text
    assert "review_receipt" not in plain.json()
    fake = "csv2.9999999999." + "a" * 64
    assert _request(client, IMPORT, confirm="true", receipt=fake).status_code == 409
    assert _state(engine) == before


def test_receipt_cannot_import_into_a_recreated_campaign_with_the_same_id(
    client: TestClient, engine, monkeypatch,
) -> None:
    def no_dispatch(*args, **kwargs):
        raise AssertionError("Fictional generation test must not enqueue or dial")

    monkeypatch.setattr("app.campaign_dispatch._publish", no_dispatch)
    monkeypatch.setattr("app.campaign_dispatch.dial_prepared_call", no_dispatch)
    _prepare(client)
    campaign_url = CONTACTS.removesuffix("/contacts")
    initial = client.get(campaign_url).json()
    reviewed = _request(client, PREVIEW, review=True)
    assert reviewed.status_code == 200, reviewed.text
    old_receipt = reviewed.json()["review_receipt"]

    removed = client.delete(campaign_url)
    assert removed.status_code == 204, removed.text
    _prepare(client)
    replacement = client.get(campaign_url).json()
    assert replacement["id"] == initial["id"]
    assert replacement["created_at"] != initial["created_at"]
    before = _state(engine)

    denied = _request(client, IMPORT, confirm="true", receipt=old_receipt)
    assert denied.status_code == 409
    assert denied.headers["cache-control"] == "no-store"
    assert client.get(CONTACTS).json()["items"] == []
    assert _state(engine) == before

    renewed = _request(client, PREVIEW, review=True)
    assert renewed.status_code == 200, renewed.text
    # A consent update on this same campaign changes updated_at, not its
    # generation. The receipt still works but does not confer consent.
    assert client.patch(campaign_url, json={"consent_confirmed": False}).status_code == 200
    imported = _request(client, IMPORT, confirm="true", receipt=renewed.json()["review_receipt"])
    assert imported.status_code == 201, imported.text
    assert imported.json()["campaign_consent"] == "consent_withdrawn"
    assert imported.json()["imported"] == 3
    assert all(row["consent_confirmed"] is None for row in client.get(CONTACTS).json()["items"])
    after = _state(engine)
    for key in before.keys() - {"CampaignContact", "OutboundCampaign"}:
        assert after[key] == before[key]


def test_mapped_import_rechecks_generation_at_the_contact_write_boundary(
    client: TestClient, engine, monkeypatch,
) -> None:
    from app.api.routes import campaigns

    _prepare(client)
    campaign_id = "camp_mapped_fixture"
    review = _request(client, PREVIEW, review=True)
    assert review.status_code == 200, review.text
    original_parser = campaigns.mapped_campaign_csv_rows
    after_replacement = None

    def replace_during_parse(raw, mapping):
        nonlocal after_replacement
        parsed = original_parser(raw, mapping)
        # Run a deterministic fixture replacement after the receipt check,
        # but before the import transaction attempts contact writes.
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            campaign = session.get(OutboundCampaign, campaign_id)
            assert campaign is not None
            newer = OutboundCampaign(
                id=campaign.id,
                agent_id=campaign.agent_id,
                name="Fictional second generation",
                created_at=campaign.created_at + timedelta(seconds=1),
            )
            session.delete(campaign)
            session.flush()
            session.add(newer)
            session.commit()
        after_replacement = _state(engine)
        return parsed

    monkeypatch.setattr(campaigns, "mapped_campaign_csv_rows", replace_during_parse)
    response = _request(client, IMPORT, confirm="true", receipt=review.json()["review_receipt"])
    assert response.status_code == 409, response.text
    assert after_replacement is not None
    assert _state(engine) == after_replacement
    assert client.get(CONTACTS).json()["items"] == []
