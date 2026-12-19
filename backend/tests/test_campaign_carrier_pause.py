"""Account-level campaign holds using real HTTPX encoding and a fake carrier."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta
from threading import Event
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app import call_control, campaign_dispatch
from app.call_control import apply_dial_accepted
from app.campaign_dispatch import (
    claim_job,
    cleanup_dispatch_records,
    pause_campaign,
    process_job,
    sync_attempt_for_call,
)
from app.carrier import (
    CarrierAccountRejectedError,
    CarrierAmbiguousError,
    CarrierRequestError,
    DialResult,
    TwilioCredentials,
    place_outbound_call,
    twilio_signature,
)
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CarrierConnection,
    CarrierEvent,
    CarrierNumber,
    DoNotCallEntry,
    OutboundCampaign,
    PhoneNumber,
    RuntimeSession,
)
from app.security import encrypt_secret
from app.seed import seed_demo_data, seed_telephony_data
from tests.conftest import ACME_WORKSPACE_ID, DEMO_WORKSPACE_ID, seed_test_accounts
from tests.conftest import client as authenticated_client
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


@pytest.fixture()
def sqlite_file_engine(tmp_path):
    """A real shared file, so each simultaneous session sees its own transaction."""
    engine = create_engine(f"sqlite:///{tmp_path / 'carrier-hold.sqlite3'}")
    try:
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            seed_test_accounts(session)
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            seed_demo_data(session)
            seed_telephony_data(session)
        yield engine
    finally:
        engine.dispose()


def test_uncommitted_provider_hold_is_invisible_and_rolls_back(sqlite_file_engine):
    engine = sqlite_file_engine
    (contact_id,) = _seed_campaign(engine, agent_id=HOTEL_AGENT, phones=("2025550150",))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as setup:
        setup.add(CampaignDispatchJob(
            id="rollback-queued", campaign_id=CAMPAIGN, contact_id=contact_id,
            eligible_at=FIXED_NOW,
        ))
        setup.commit()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as writer:
        campaign = writer.get(OutboundCampaign, CAMPAIGN)
        assert campaign.status == "running"
        result = pause_campaign(
            writer, campaign, reason="carrier_authentication", now=FIXED_NOW,
            commit=False, running_only=True,
        )
        assert result == {"jobs": 1} and campaign.status == "paused"
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as reader:
            assert (
                writer.connection().connection.driver_connection
                is not reader.connection().connection.driver_connection
            )
            assert reader.get(OutboundCampaign, CAMPAIGN).status == "running", "hold leaked"
            assert reader.get(CampaignDispatchJob, "rollback-queued").status == "queued"
        writer.rollback()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as reader:
        assert reader.get(OutboundCampaign, CAMPAIGN).pause_reason == ""
        assert reader.get(CampaignDispatchJob, "rollback-queued").status == "queued"


def test_worker_401_accounting_fault_rolls_back_hold_with_no_partial_state(
    sqlite_file_engine, monkeypatch, mock_twilio,
):
    engine = sqlite_file_engine
    replies, posts, _ = mock_twilio
    _seed_campaign(engine, agent_id=HOTEL_AGENT, phones=("2025550151", "2025550152"))
    client_scope = authenticated_client.__wrapped__(engine)
    try:
        client = next(client_scope)
        response = client.post(f"{PATH}/run", json={"limit": 2})
        assert response.status_code == 202, response.text
        failed, sibling = response.json()["job_ids"]
        seen_while_uncommitted = []

        def fail_after_pause(writer, **_):
            assert writer.get(OutboundCampaign, CAMPAIGN).status == "paused"
            with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as reader:
                seen_while_uncommitted.append((
                    reader.get(OutboundCampaign, CAMPAIGN).status,
                    reader.get(CampaignDispatchJob, sibling).status,
                ))
            raise RuntimeError("synthetic accounting failure")

        monkeypatch.setattr("app.campaign_dispatch._abort_attempt", fail_after_pause)
        replies.append(httpx.Response(401, json={"code": 20003}))
        with pytest.raises(RuntimeError, match="synthetic accounting failure"):
            _run(failed, engine)
        assert len(posts) == 1
        assert seen_while_uncommitted == [("running", "queued")], "partial campaign hold leaked"
        assert client.get(PATH).json()["status"] == "running"
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as reader:
            assert reader.get(CampaignDispatchJob, sibling).status == "queued"
            # Only pre-request state was already committed. No rejection state
            # was saved, and this in-flight job is not safe to dial a second time.
            job = reader.get(CampaignDispatchJob, failed)
            assert job.status == "dialing"
            attempt = reader.get(CampaignAttempt, job.attempt_id)
            assert attempt.status == "dialing"
            call = reader.get(Call, attempt.call_id)
            assert call.status == "in_progress" and call.carrier_request_state == "pending"
        assert _run(failed, engine)["reason"] == "not_claimable"
        assert len(posts) == 1
    finally:
        client_scope.close()


@pytest.fixture()
def signed_client(sqlite_file_engine, mock_twilio):
    engine = sqlite_file_engine
    _, _, credentials = mock_twilio
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(CarrierConnection(
            id="signed-fixture-account", name="Mock Twilio", account_ref=ACCOUNT,
            credentials_encrypted=encrypt_secret(credentials.auth_token), status="verified",
        ))
        session.flush()
        session.add(CarrierNumber(
            id="signed-fixture-number", carrier_connection_id="signed-fixture-account",
            phone_number_id="pn_01", account_sid=ACCOUNT, number_sid="PN" + "1" * 32,
            normalized_number="4155550138", capabilities={"voice": True},
        ))
        session.commit()
    scope = authenticated_client.__wrapped__(engine)
    try:
        client = next(scope)

        def send(call_id, *, sid=FIRST_SID, status="in-progress", valid=True):
            path = f"/api/v1/telephony/twilio/status?call_id={call_id}"
            data = {"AccountSid": ACCOUNT, "CallSid": sid, "CallStatus": status}
            signature = twilio_signature(
                credentials.auth_token, "https://sandbox.example.test" + path, data,
            )
            return client.post(
                path, data=data, headers={"X-Twilio-Signature": signature if valid else "invalid"},
            )

        yield client, send
    finally:
        scope.close()


def _enqueue_signed_test_jobs(client, engine):
    _seed_campaign(engine, agent_id=HOTEL_AGENT, phones=("2025550160", "2025550161"))
    queued = client.post(f"{PATH}/run", json={"limit": 2})
    assert queued.status_code == 202, queued.text
    return queued.json()["job_ids"]


def _carrier_call_from_form(data):
    return parse_qs(urlsplit(data["StatusCallback"][0]).query)["call_id"][0]


def test_signed_acceptance_before_account_rejection_keeps_runtime_and_siblings(
    signed_client, sqlite_file_engine, mock_twilio,
):
    client, send = signed_client
    engine = sqlite_file_engine
    replies, posts, _ = mock_twilio
    first, second = _enqueue_signed_test_jobs(client, engine)

    def accepted_before_response(_req, data):
        assert send(_carrier_call_from_form(data)).status_code == 204
        return httpx.Response(401, json={"code": 20003})

    replies.append(accepted_before_response)
    assert _run(first, engine)["status"] == "accepted"
    assert client.get(PATH).json()["status"] == "running"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, _carrier_call_from_form(posts[0]))
        assert (call.status, call.provider_call_id) == ("in_progress", FIRST_SID)
        assert session.get(RuntimeSession, call.runtime_session_id).status == "active"
        assert session.get(CampaignDispatchJob, first).status == "accepted"
        assert session.get(CampaignDispatchJob, second).status == "queued"


def test_late_signed_acceptance_blocks_only_pending_contact_and_is_deduplicated(
    signed_client, sqlite_file_engine, mock_twilio,
):
    client, send = signed_client
    engine = sqlite_file_engine
    replies, posts, _ = mock_twilio
    first, second = _enqueue_signed_test_jobs(client, engine)
    replies.append(httpx.Response(401, json={"code": 20003}))
    assert _run(first, engine)["status"] == "blocked"
    call_id = _carrier_call_from_form(posts[0])
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, call_id)
        attempt_id = call.campaign_attempt_id
        assert call.carrier_request_state == "account_rejected"

    # A stale worker may already hold a pre-dial claim by the time the signed
    # receipt arrives. The same-account evidence fences that claim, not others.
    assert client.post(f"{PATH}/resume").json()["status"] == "running"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert claim_job(
            session, job_id=first, workspace_id=DEMO_WORKSPACE_ID,
            worker_id="before-receipt", now=FIXED_NOW,
        )
    assert send(call_id, valid=False).status_code == 403
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(CampaignDispatchJob, first).status == "claimed"
    assert send(call_id).status_code == 204
    assert send(call_id).status_code == 204
    assert send(call_id, sid=SECOND_SID, status="completed").status_code == 403

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, call_id)
        attempt = session.get(CampaignAttempt, attempt_id)
        job = session.get(CampaignDispatchJob, first)
        assert call.carrier_request_state == "reject_conflict"
        assert call.provider_call_id == attempt.provider_call_id == FIRST_SID
        assert call.status == "failed"  # do not reopen the locally ended runtime
        assert attempt.status == "review"
        assert job.status == "blocked" and job.claim_token is None and job.lease_expires_at is None
        assert session.get(CampaignContact, attempt.contact_id).status == "ambiguous"
        assert session.get(CampaignDispatchJob, second).status == "queued"
        events = session.exec(select(CarrierEvent).where(CarrierEvent.call_id == call_id)).all()
        assert len(events) == 1

    assert _run(first, engine)["status"] == "blocked"
    reconcile = f"{PATH}/attempts/{attempt_id}/reconcile"
    refused = client.post(reconcile, json={"resolution": "no_call", "note": "contradicted by SID"})
    assert refused.status_code == 409 and "carrier_rejection_conflict" in refused.text
    resolved = client.post(reconcile, json={"resolution": "cancelled", "note": "verified fixture"})
    assert resolved.status_code == 200, resolved.text
    assert _run(first, engine)["status"] == "terminal"
    assert len(posts) == 1


def test_signed_callback_cannot_commit_inside_the_rejection_writer_window(
    signed_client, sqlite_file_engine, mock_twilio, monkeypatch,
):
    client, send = signed_client
    engine = sqlite_file_engine
    replies, posts, _ = mock_twilio
    first, second = _enqueue_signed_test_jobs(client, engine)
    callback_entered, callback_acquired_write = Event(), Event()
    initial_begin = call_control.begin_sqlite_write
    initial_observe = campaign_dispatch._observed_carrier_result

    def callback_begin(session):
        callback_entered.set()
        initial_begin(session)
        callback_acquired_write.set()

    monkeypatch.setattr(call_control, "begin_sqlite_write", callback_begin)
    inflight = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        def observe_then_race(session, call, when):
            observed = initial_observe(session, call, when)
            assert observed is None
            inflight.append(pool.submit(send, call.id))
            assert callback_entered.wait(4)
            assert not callback_acquired_write.wait(0.15)
            assert not inflight[0].done()
            return observed

        monkeypatch.setattr(campaign_dispatch, "_observed_carrier_result", observe_then_race)
        replies.append(httpx.Response(401, json={"code": 20003}))
        assert _run(first, engine)["status"] == "blocked"
        signed = inflight[0].result(timeout=7)
        assert signed.status_code == 204, signed.text
    assert callback_acquired_write.is_set()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.get(Call, _carrier_call_from_form(posts[0]))
        assert call.carrier_request_state == "reject_conflict"
        assert session.get(CampaignDispatchJob, second).status == "blocked"
    assert client.get(PATH).json()["pause_reason"] == "carrier_authentication"
    assert client.post(f"{PATH}/resume").json()["status"] == "running"
    assert _run(first, engine)["status"] == "blocked"
    assert len(posts) == 1


def test_late_rejection_conflict_does_not_steal_a_newer_in_flight_lease(
    signed_client, sqlite_file_engine, mock_twilio,
):
    client, send = signed_client
    engine = sqlite_file_engine
    replies, posts, _ = mock_twilio
    first, _second = _enqueue_signed_test_jobs(client, engine)
    replies.append(httpx.Response(401, json={"code": 20003}))
    assert _run(first, engine)["status"] == "blocked"
    assert client.post(f"{PATH}/resume").json()["status"] == "running"
    call_id = _carrier_call_from_form(posts[0])
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(CampaignDispatchJob, first)
        old = session.get(CampaignAttempt, job.attempt_id)
        old_id = old.id
        newer = CampaignAttempt(
            campaign_id=job.campaign_id, contact_id=job.contact_id, job_id=job.id,
            attempt_number=2, status="dialing", dialed_at=FIXED_NOW,
        )
        session.add(newer)
        session.flush()
        new_id = newer.id
        job.attempt_id = new_id
        job.status = "dialing"
        job.claim_token = "new-lease-token"
        job.lease_expires_at = FIXED_NOW + timedelta(minutes=3)
        session.add(job)
        session.commit()
    assert send(call_id).status_code == 204
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(CampaignDispatchJob, first)
        assert job.attempt_id == new_id and job.status == "dialing"
        assert job.claim_token == "new-lease-token"
        assert session.get(CampaignAttempt, old_id).status == "review"
        assert session.get(CampaignAttempt, new_id).status == "dialing"
    response = client.post(
        f"{PATH}/attempts/{old_id}/reconcile",
        json={"resolution": "cancelled", "note": "fixture"},
    )
    assert response.status_code == 409
    assert len(posts) == 1


def test_retention_keeps_unresolved_carrier_review_job_after_resume(
    signed_client, sqlite_file_engine, mock_twilio, monkeypatch,
):
    client, send = signed_client
    engine = sqlite_file_engine
    replies, posts, _ = mock_twilio
    first, second = _enqueue_signed_test_jobs(client, engine)
    replies.append(httpx.Response(401, json={"code": 20003}))
    assert _run(first, engine)["status"] == "blocked"
    call_id = _carrier_call_from_form(posts[0])
    assert send(call_id).status_code == 204
    assert client.post(f"{PATH}/resume").json()["status"] == "running"
    old_after_cutoff = FIXED_NOW + timedelta(days=5)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(CampaignDispatchJob, first)
        job.updated_at = FIXED_NOW
        attempt_id = job.attempt_id
        assert job.status == "blocked"
        assert session.get(CampaignAttempt, attempt_id).status == "review"
        session.add(job)
        session.commit()
        counts = cleanup_dispatch_records(
            session, now=old_after_cutoff, record_retention_days=1, request_retention_days=1000,
        )
        assert (counts["jobs"], counts["attempts"]) == (0, 0)
        assert session.get(CampaignDispatchJob, first) is not None
        assert session.get(CampaignAttempt, attempt_id).status == "review"

    monkeypatch.setattr(campaign_dispatch, "utcnow", lambda: old_after_cutoff)
    closed = client.post(
        f"{PATH}/attempts/{attempt_id}/reconcile",
        json={"resolution": "cancelled", "note": "reviewed fixture carrier receipt"},
    )
    assert closed.status_code == 200, closed.text
    after_close_cutoff = old_after_cutoff + timedelta(days=2)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        before_cutoff = cleanup_dispatch_records(
            session, now=old_after_cutoff, record_retention_days=1, request_retention_days=1000,
        )
        assert before_cutoff["jobs"] == 0
        removed = cleanup_dispatch_records(
            session, now=after_close_cutoff, record_retention_days=1, request_retention_days=1000,
        )
        assert (removed["jobs"], removed["attempts"]) == (1, 1)
        assert session.get(CampaignDispatchJob, first) is None
        assert session.get(CampaignAttempt, attempt_id) is None
        assert session.get(Call, call_id).provider_call_id == FIRST_SID
        assert session.get(CampaignDispatchJob, second).status == "queued"
    assert len(posts) == 1
