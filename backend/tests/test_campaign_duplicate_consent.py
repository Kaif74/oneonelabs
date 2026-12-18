import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.campaign_dispatch import campaign_consent
from app.models import Call, CampaignAttempt, CampaignContact, CampaignDispatchJob, OutboundCampaign


def _effective_consent(
    engine: Engine, campaign_id: str, contact_id: int
) -> tuple[bool, str]:
    with Session(engine) as session:
        campaign = session.get(OutboundCampaign, campaign_id)
        contact = session.get(CampaignContact, contact_id)
        assert campaign is not None and contact is not None
        assert contact.campaign_id == campaign.id
        return campaign_consent(campaign, contact)


@pytest.mark.parametrize("source_withdrawn", [False, True])
def test_duplicate_requires_consent_for_its_own_audience(
    client: TestClient,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    source_withdrawn: bool,
) -> None:
    def forbid_dispatch(*args, **kwargs):
        pytest.fail("Duplicating or updating consent must not place or enqueue calls")

    monkeypatch.setattr("app.campaign_dispatch._publish", forbid_dispatch)
    monkeypatch.setattr("app.campaign_dispatch.dial_prepared_call", forbid_dispatch)

    prefix = "/api/v1/campaigns"
    response = client.post(
        prefix,
        json={
            "name": "Fictional source audience",
            "agent_id": "appointment-reminder-agent",
            "consent_confirmed": True,
            "consent_source": "Original fictional audience opt-in",
        },
    )
    assert response.status_code == 201, response.text
    source_id = response.json()["id"]
    source_url = f"{prefix}/{source_id}"
    imported = client.post(
        f"{source_url}/contacts",
        json={"contacts": [{"phone": "+1 202-555-0123"}]},
    )
    assert imported.status_code == 201, imported.text
    if source_withdrawn:
        response = client.patch(source_url, json={"consent_confirmed": False})
        assert response.status_code == 200, response.text
        assert response.json()["consent_withdrawn_at"] is not None
    source = client.get(source_url).json()
    source_audience = client.get(f"{source_url}/contacts").json()
    assert source["consent_confirmed"] == (not source_withdrawn)
    assert source["consent_confirmed_at"] is not None
    assert source["consent_confirmed_by"]

    response = client.post(f"{source_url}/duplicate")
    assert response.status_code == 201, response.text
    copy = response.json()
    copy_id = copy["id"]
    copy_url = f"{prefix}/{copy_id}"
    for payload in (copy, client.get(copy_url).json()):
        assert payload["status"] == "draft"
        assert payload["consent_confirmed"] is False
        assert payload["consent_source"] == ""
        assert payload["consent_confirmed_by"] == ""
        assert payload["consent_confirmed_at"] is None
        assert payload["consent_withdrawn_at"] is None
    assert client.get(f"{copy_url}/contacts").json()["total"] == 0

    # Import a different audience. None of the source evidence can substitute
    # for a new contact-level or campaign-level confirmation.
    imported = client.post(
        f"{copy_url}/contacts",
        json={"contacts": [{"phone": "+1 202-555-0124"}, {"phone": "+1 202-555-0125"}]},
    )
    assert imported.status_code == 201, imported.text
    contacts = client.get(f"{copy_url}/contacts").json()["items"]
    assert len(contacts) == 2
    assert all(contact["consent_confirmed"] is None for contact in contacts)
    first, second = (contact["id"] for contact in contacts)
    assert _effective_consent(engine, copy_id, first) == (False, "consent_missing")
    assert _effective_consent(engine, copy_id, second) == (False, "consent_missing")

    invalid = client.patch(copy_url, json={"consent_confirmed": True})
    assert invalid.status_code == 422, invalid.text
    first_consent_url = f"{copy_url}/contacts/{first}/consent"
    confirmed = client.post(
        first_consent_url,
        json={"consent_confirmed": True, "consent_source": "Fictional contact opt-in"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert _effective_consent(engine, copy_id, first) == (True, "")
    assert _effective_consent(engine, copy_id, second) == (False, "consent_missing")

    withdrawn = client.post(first_consent_url, json={"consent_confirmed": False})
    assert withdrawn.status_code == 200, withdrawn.text
    confirmed = client.patch(
        copy_url, json={"consent_confirmed": True, "consent_source": "Fictional new list opt-in"}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert _effective_consent(engine, copy_id, first) == (False, "consent_withdrawn")
    assert _effective_consent(engine, copy_id, second) == (True, "")

    assert client.get(copy_url).json()["status"] == "draft"
    assert client.get(source_url).json() == source
    assert client.get(f"{source_url}/contacts").json() == source_audience
    with Session(engine) as session:
        for model in (CampaignDispatchJob, CampaignAttempt, Call):
            assert session.exec(
                select(model).where(model.campaign_id.in_([source_id, copy_id]))
            ).first() is None
