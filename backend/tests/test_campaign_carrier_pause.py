"""Account-level campaign holds using real HTTPX encoding and a fake carrier."""

from datetime import UTC, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlmodel import select

from app.call_control import apply_dial_accepted
from app.campaign_dispatch import claim_job, process_job, sync_attempt_for_call
from app.carrier import (
    CarrierAccountRejectedError,
    CarrierAmbiguousError,
    CarrierRequestError,
    DialResult,
    TwilioCredentials,
    place_outbound_call,
)
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    DoNotCallEntry,
    PhoneNumber,
)
from tests.conftest import ACME_WORKSPACE_ID, DEMO_WORKSPACE_ID
from tests.test_campaign_dispatch import FIXED_NOW, HOTEL_AGENT, _patch_clock, _seed_campaign

CAMPAIGN = "camp_dispatch"
PATH = f"/api/v1/campaigns/{CAMPAIGN}"
ACCOUNT = "AC" + "1" * 32
FIRST_SID = "CA" + "1" * 32
SECOND_SID = "CA" + "2" * 32
PRIVATE = "private-provider-response-not-for-records"


@pytest.fixture()
def mock_twilio(monkeypatch):
    _patch_clock(monkeypatch)
    monkeypatch.setenv("ONEONE_TELEPHONY_PUBLIC_BASE_URL", "https://sandbox.example.test")
    get_settings.cache_clear()
    monkeypatch.setattr("app.campaign_dispatch._publish", lambda *_: True)
    credentials = TwilioCredentials(
        account_sid=ACCOUNT, auth_token="mock-only", workspace_id=DEMO_WORKSPACE_ID,
    )
    monkeypatch.setattr("app.outbound_calls.resolve_outbound_credentials", lambda *_: credentials)
    monkeypatch.setattr("app.carrier._telnyx_dial", lambda *_: pytest.fail("Unexpected carrier"))
    replies = []
    posts = []

    def respond(request: httpx.Request):
        assert request.url.host == "api.twilio.com"
        assert request.url.path == f"/2010-04-01/Accounts/{ACCOUNT}/Calls.json"
        assert request.method == "POST"
        assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
        data = parse_qs(request.content.decode())
        assert set(data) == {
            "To", "From", "Url", "StatusCallback", "StatusCallbackMethod", "StatusCallbackEvent",
        }
        assert data["StatusCallbackMethod"] == ["POST"]
        assert data["StatusCallbackEvent"] == ["initiated", "ringing", "answered", "completed"]
        for key, route in (("Url", "voice"), ("StatusCallback", "status")):
            callback = urlsplit(data[key][0])
            assert callback.netloc == "sandbox.example.test"
            assert callback.path == f"/api/v1/telephony/twilio/{route}"
        posts.append(data)
        assert replies, "Unexpected carrier request"
        reply = replies.pop(0)
        return reply(request, data) if callable(reply) else reply

    monkeypatch.setattr(
        "app.carrier._twilio_client",
        lambda: httpx.Client(transport=httpx.MockTransport(respond)),
    )
    return replies, posts, credentials


def _utc(value):
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)

def _run(job, engine, *, now=FIXED_NOW, workspace=DEMO_WORKSPACE_ID):
    return process_job(job, workspace, engine=engine, now=now, publish=lambda *_: True)


@pytest.mark.parametrize(("status", "code", "reason"), [
    (401, None, "carrier_authentication"),
    (403, 20003, "carrier_authentication"),
    (400, 20005, "carrier_account_inactive"),
    (403, 21215, None),             # destination permission, not account authentication
    (403, "20005", None),           # not the provider's typed error shape
    (402, None, None),              # unsupported account diagnosis
    (429, 20429, None),             # concurrency throttle
    (503, 20005, "ambiguous"),       # status wins when acceptance is uncertain
])
def test_only_confirmed_account_replies_are_typed(mock_twilio, status, code, reason):
    replies, posts, credentials = mock_twilio
    replies.append(httpx.Response(status, json={"code": code, "message": PRIVATE}))
    number = PhoneNumber(
        id="fixture", number="+12025550199", label="Fixture", provider="Twilio", status="active",
    )
    with pytest.raises(CarrierRequestError) as raised:
        place_outbound_call(number, "+12025550101", credentials=credentials, call_id="fixture")
    if reason == "ambiguous":
        assert isinstance(raised.value, CarrierAmbiguousError)
    elif reason:
        assert isinstance(raised.value, CarrierAccountRejectedError)
        assert raised.value.reason == reason
    else:
        assert type(raised.value) is CarrierRequestError
    assert PRIVATE not in str(raised.value)
    assert posts[0]["From"] == ["+12025550199"]
    assert posts[0]["To"] == ["+12025550101"]
    assert urlsplit(posts[0]["StatusCallback"][0]).query == "call_id=fixture"


@pytest.mark.parametrize(("http_status", "code", "reason"), [
    (401, 20003, "carrier_authentication"), (400, 20005, "carrier_account_inactive"),
])
def test_account_hold_preserves_due_work_and_requires_guarded_api_resume(
    client, engine, monkeypatch, mock_twilio, http_status, code, reason,
):
    replies, posts, _ = mock_twilio
    phones = ("2025550100", "2025550101", "2025550102", "2025550103", "2025550104")
    contacts = _seed_campaign(engine, agent_id=HOTEL_AGENT, phones=phones)
    (foreign_contact,) = _seed_campaign(
        engine, workspace_id=ACME_WORKSPACE_ID, campaign_id="foreign_carrier",
        agent_id=HOTEL_AGENT, phones=("2025550110",),
    )
    later = FIXED_NOW + timedelta(days=1, hours=4)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        future = session.get(CampaignContact, contacts[-1])
        future.next_attempt_at = later
        session.add(future)
        session.commit()
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(CampaignDispatchJob(
            id="foreign_carrier_job", campaign_id="foreign_carrier", contact_id=foreign_contact,
            eligible_at=FIXED_NOW,
        ))
        session.commit()

    queued = client.post(f"{PATH}/run", json={"limit": len(phones)})
    assert queued.status_code == 202, queued.text
    accepted, rejected, dnc_job, consent_job, future_job = queued.json()["job_ids"]
    replies.append(httpx.Response(201, json={"sid": FIRST_SID, "account_sid": ACCOUNT}))
    assert _run(accepted, engine)["status"] == "accepted"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert claim_job(
            session, job_id=dnc_job, workspace_id=DEMO_WORKSPACE_ID,
            worker_id="claimed-before-hold", now=FIXED_NOW,
        )

    replies.append(httpx.Response(http_status, json={"code": code, "message": PRIVATE}))
    assert _run(rejected, engine) == {"status": "blocked", "reason": reason}
    summary = client.get(PATH).json()
    assert summary["status"] == "paused"
    assert summary["pause_reason"] == reason and summary["completed"] == 1
    paused_at = summary["paused_at"]
    report = client.get(f"{PATH}/dispatch")
    assert report.status_code == 200 and PRIVATE not in report.text
    assert client.post(f"{PATH}/run", json={"limit": 1}).status_code == 409
    assert _run(rejected, engine, now=FIXED_NOW + timedelta(seconds=1))["status"] == "blocked"
    assert _run(dnc_job, engine)["status"] == "blocked"
    assert _run(rejected, engine, workspace=ACME_WORKSPACE_ID)["reason"] == "job_not_found"
    assert client.get(PATH).json()["paused_at"] == paused_at
    assert len(posts) == 2

    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        assert session.get(CampaignDispatchJob, "foreign_carrier_job").status == "queued"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CampaignDispatchJob, accepted).status == "accepted"
        held_claim = session.get(CampaignDispatchJob, dnc_job)
        assert held_claim.status == "blocked"
        assert held_claim.claim_token is None and held_claim.lease_expires_at is None
        assert _utc(session.get(CampaignDispatchJob, future_job).eligible_at) == later
        rejected_call = session.exec(select(Call).where(Call.to_number == phones[1])).one()
        assert rejected_call.status == "failed" and not rejected_call.provider_call_id
        attempt = session.get(CampaignAttempt, rejected_call.campaign_attempt_id)
        assert attempt.status == "cancelled" and PRIVATE not in attempt.error
        assert session.get(CampaignContact, contacts[1]).attempts == 0

        session.add(DoNotCallEntry(phone=phones[2], reason="Synthetic opt-out"))
        contact = session.get(CampaignContact, contacts[3])
        contact.consent_withdrawn_at = FIXED_NOW
        session.add(contact)
        session.commit()

    # Even a now-healthy carrier does not resume work until an operator clicks Resume.
    replies.append(httpx.Response(201, json={"sid": SECOND_SID, "account_sid": ACCOUNT}))
    assert _run(rejected, engine)["status"] == "blocked"
    assert len(posts) == 2
    _patch_clock(monkeypatch, hour=21)
    resumed = client.post(f"{PATH}/resume")
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "running"
    next_open = (FIXED_NOW + timedelta(days=1)).replace(hour=9)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CampaignDispatchJob, accepted).status == "accepted"
        assert session.get(CampaignDispatchJob, dnc_job).status == "cancelled"
        assert session.get(CampaignDispatchJob, consent_job).pause_reason == "consent_withdrawn"
        assert _utc(session.get(CampaignDispatchJob, future_job).eligible_at) == later
        retry = session.get(CampaignDispatchJob, rejected)
        assert retry.status == "queued" and _utc(retry.eligible_at) == next_open
    assert _run(rejected, engine, now=next_open - timedelta(seconds=1))["reason"] == "not_claimed"
    _patch_clock(monkeypatch, hour=9)
    assert _run(rejected, engine, now=next_open)["status"] == "accepted"
    assert [form["To"][0] for form in posts] == [phones[0], phones[1], phones[1]]


@pytest.mark.parametrize("existing_event", ["manual_pause", "acceptance"])
def test_later_typed_rejection_cannot_override_stronger_existing_evidence(
    client, engine, mock_twilio, existing_event,
):
    replies, _, _ = mock_twilio
    _seed_campaign(
        engine, agent_id=HOTEL_AGENT, phones=("2025550120", "2025550121"),
    )
    response = client.post(f"{PATH}/run", json={"limit": 2})
    assert response.status_code == 202, response.text
    first, second = response.json()["job_ids"]

    def concurrent_event(_request, data):
        if existing_event == "manual_pause":
            assert client.post(f"{PATH}/pause").json()["pause_reason"] == "manual"
        elif existing_event == "acceptance":
            call_id = parse_qs(urlsplit(data["StatusCallback"][0]).query)["call_id"][0]
            with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
                call = session.get(Call, call_id)
                assert apply_dial_accepted(
                    session, call,
                    DialResult(FIRST_SID, call.from_number, call.to_number, ACCOUNT),
                )
                sync_attempt_for_call(session, call, received_at=FIXED_NOW)
                session.commit()
        return httpx.Response(401, json={"code": 20003})

    replies.append(concurrent_event)
    result = _run(first, engine)
    campaign = client.get(PATH).json()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        if existing_event == "manual_pause":
            assert campaign["pause_reason"] == "manual" and result["status"] == "blocked"
            assert session.get(CampaignDispatchJob, second).pause_reason == "manual"
        else:
            assert campaign["status"] == "running" and result["status"] == "accepted"
            assert session.get(CampaignDispatchJob, second).status == "queued"


@pytest.mark.parametrize(("status", "code", "expected"), [
    (403, 21215, "terminal"), (429, 20429, "terminal"), (502, 20005, "ambiguous"),
])
def test_uncertain_or_contact_specific_rejection_does_not_pause_campaign(
    client, engine, mock_twilio, status, code, expected,
):
    replies, _, _ = mock_twilio
    _seed_campaign(engine, agent_id=HOTEL_AGENT, phones=("2025550130", "2025550131"))
    response = client.post(f"{PATH}/run", json={"limit": 2})
    assert response.status_code == 202, response.text
    first, second = response.json()["job_ids"]
    replies.append(httpx.Response(status, json={"code": code, "message": PRIVATE}))
    assert _run(first, engine)["status"] == expected
    assert client.get(PATH).json()["status"] == "running"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CampaignDispatchJob, second).status == "queued"



def test_rejected_due_retry_preserves_the_deadline_and_attempt_budget(client, engine, mock_twilio):
    replies, _, _ = mock_twilio
    (contact_id,) = _seed_campaign(
        engine, agent_id=HOTEL_AGENT, phones=("2025550140",), retry_delays=(30,),
    )
    response = client.post(f"{PATH}/run", json={"limit": 1})
    assert response.status_code == 202, response.text
    (first,) = response.json()["job_ids"]
    replies.append(httpx.Response(201, json={"sid": FIRST_SID, "account_sid": ACCOUNT}))
    assert _run(first, engine)["status"] == "accepted"
    due = FIXED_NOW + timedelta(minutes=30)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(select(Call).where(Call.to_number == "2025550140")).one()
        call.status = "completed"
        call.outcome = "No answer"
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()
        job = session.exec(select(CampaignDispatchJob).where(
            CampaignDispatchJob.campaign_id == CAMPAIGN, CampaignDispatchJob.kind == "retry",
        )).one()
        job_id = job.id
        assert _utc(job.eligible_at) == due

    replies.append(httpx.Response(400, json={"code": 20005}))
    outcome = _run(job_id, engine, now=due)
    assert outcome == {"status": "blocked", "reason": "carrier_account_inactive"}
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        contact = session.get(CampaignContact, contact_id)
        assert contact.status == "dialed" and contact.attempts == 1
        assert _utc(contact.next_attempt_at) == due
        assert _utc(session.get(CampaignDispatchJob, job_id).eligible_at) == due
