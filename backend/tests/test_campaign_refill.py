"""Refill is driven by authorized campaign starts and never calls a carrier."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta

from sqlmodel import Session, SQLModel, create_engine, select

from app import campaign_dispatch as dispatch
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Agent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    DoNotCallEntry,
    OutboundCampaign,
    PhoneNumber,
    Workspace,
)
from app.voice_registry import release_voice_reservation, reserve_voice_capacity
from tests.conftest import DEMO_WORKSPACE_ID
from tests.test_campaign_dispatch import FIXED_NOW, LEAD_AGENT, _fake_dialer, _seed_campaign

CAMPAIGN_ID = "camp_dispatch"
PHONES = ("2025550101", "2025550102", "2025550103", "2025550104", "2025550105")


def _configure(monkeypatch, limit=1):
    monkeypatch.setenv("ONEONE_CAMPAIGN_RESUME_BATCH_LIMIT", str(limit))
    get_settings.cache_clear()
    monkeypatch.setattr(dispatch, "utcnow", lambda: FIXED_NOW)
    monkeypatch.setattr(dispatch, "_publish", lambda *_: True)

    def unexpected_carrier(*_):
        raise AssertionError("real carrier access is not allowed")

    monkeypatch.setattr(dispatch, "dial_prepared_call", unexpected_carrier)


def _recover(engine, now=FIXED_NOW, publish=lambda *_: True):
    return dispatch.recover_jobs(engine, now=now, publish=publish)


def _start(engine, campaign_id=CAMPAIGN_ID):
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        return dispatch.resume_campaign(
            session, session.get(OutboundCampaign, campaign_id), now=FIXED_NOW,
        )


def _jobs(engine, campaign_id=CAMPAIGN_ID):
    with Session(engine) as session:
        return session.exec(
            select(CampaignDispatchJob)
            .where(CampaignDispatchJob.campaign_id == campaign_id)
            .order_by(CampaignDispatchJob.created_at, CampaignDispatchJob.contact_id)
        ).all()


def _settle_without_carrier(engine, job_id):
    with Session(engine) as session:
        job = session.get(CampaignDispatchJob, job_id)
        job.status = "terminal"
        contact = session.get(CampaignContact, job.contact_id)
        contact.status = "completed"
        session.add(job)
        session.add(contact)
        session.commit()


def test_api_start_refills_after_a_mocked_completion_and_survives_broker_loss(
    client, engine, monkeypatch,
):
    monkeypatch.setenv("ONEONE_VOICE_WORKSPACE_MAX_SESSIONS", "1")
    _configure(monkeypatch)
    _seed_campaign(
        engine, status="draft", phones=PHONES[:3], retry_delays=(120,), max_attempts=2,
    )
    url = f"/api/v1/campaigns/{CAMPAIGN_ID}"
    result = client.post(f"{url}/resume")
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "running"

    first, = _jobs(engine)
    assert first.kind == "resume"
    assert _recover(engine)["refilled"] == 0
    dialed = []
    reserve_voice_capacity(
        "browser_fixture", DEMO_WORKSPACE_ID, workspace_limit=1,
        installation_limit=10, lease_seconds=60,
    )
    result = dispatch.process_job(
        first.id, DEMO_WORKSPACE_ID, engine=engine, now=FIXED_NOW,
        dialer=_fake_dialer(dialed),
    )
    assert result["reason"] in {"workspace_capacity", "capacity_workspace_capacity"}
    assert _recover(engine)["refilled"] == 0 and not dialed  # deferred work uses the slot
    release_voice_reservation("browser_fixture", DEMO_WORKSPACE_ID)

    worker_at = FIXED_NOW + timedelta(seconds=16)
    result = dispatch.process_job(
        first.id, DEMO_WORKSPACE_ID, engine=engine, now=worker_at,
        dialer=_fake_dialer(dialed),
    )
    assert result["status"] == "accepted", result
    assert _recover(engine, worker_at)["refilled"] == 0  # accepted work uses the slot

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(select(Call).where(Call.campaign_id == CAMPAIGN_ID)).one()
        call.status = "completed"
        call.outcome = "No answer"
        call.last_carrier_event_at = worker_at
        session.add(call)
        assert dispatch.sync_attempt_for_call(
            session, call, received_at=worker_at,
        ).startswith("terminal:")
        session.commit()

    counts = _recover(engine, worker_at, publish=lambda *_: False)
    assert counts["refilled"] == counts["publish_failed"] == 1
    by_kind = {job.kind: job for job in _jobs(engine)}
    assert by_kind["resume"].id == first.id
    retry, refill = by_kind["retry"], by_kind["refill"]
    assert retry.kind == "retry"
    assert retry.eligible_at.replace(tzinfo=UTC) == worker_at + timedelta(minutes=120)
    assert refill.kind == "refill" and refill.dispatched_at is None

    published = []
    counts = _recover(engine, worker_at, publish=lambda *args: published.append(args) or True)
    assert counts["refilled"] == 0 and published == [(refill.id, DEMO_WORKSPACE_ID)]
    assert len(_jobs(engine)) == 3 and dialed == [PHONES[0]]

    result = dispatch.process_job(
        refill.id, DEMO_WORKSPACE_ID, engine=engine, now=worker_at,
        dialer=_fake_dialer(dialed), publish=lambda *_: True,
    )
    assert result["status"] == "accepted", result


def test_only_explicit_nonempty_start_arms_refill(client, engine, monkeypatch):
    _configure(monkeypatch)
    _seed_campaign(engine, phones=PHONES[:3])
    _seed_campaign(engine, campaign_id="planned", status="scheduled", phones=PHONES[:3])
    _seed_campaign(engine, campaign_id="empty", status="draft", phones=())
    url = f"/api/v1/campaigns/{CAMPAIGN_ID}"
    result = client.post(f"{url}/run", json={"limit": 1})
    assert result.status_code == 202 and result.json()["enqueued"] == 1
    first, = _jobs(engine)
    _settle_without_carrier(engine, first.id)
    assert client.post("/api/v1/campaigns/empty/resume").status_code == 200
    assert client.post(
        "/api/v1/campaigns/empty/contacts", json={"contacts": [{"phone": PHONES[0]}]},
    ).status_code == 201

    assert _recover(engine, FIXED_NOW + timedelta(days=1))["refilled"] == 0
    assert len(_jobs(engine)) == 1
    assert _jobs(engine, "planned") == _jobs(engine, "empty") == []
    # Calling Run, starting with no contacts or reaching a planning date are
    # not standing authorizations to queue the remaining contacts.
    with Session(engine) as session:
        assert session.exec(
            select(CampaignDispatchRun).where(CampaignDispatchRun.action == "refill")
        ).all() == []
        assert session.get(OutboundCampaign, "planned").status == "scheduled"


def test_refill_rechecks_dnc_consent_window_and_exact_original_audience(engine, monkeypatch):
    _configure(monkeypatch)
    _, withdrawn, dnc, replaced, valid = _seed_campaign(
        engine, status="draft", phones=PHONES,
    )
    assert _start(engine)["created"] == 1
    first, = _jobs(engine)
    _settle_without_carrier(engine, first.id)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        contact = session.get(CampaignContact, withdrawn)
        contact.consent_withdrawn_at = FIXED_NOW
        session.add(contact)
        session.add(DoNotCallEntry(phone=PHONES[2], reason="Test opt-out"))
        session.delete(session.get(CampaignContact, replaced))
        session.flush()
        session.add(CampaignContact(
            id=replaced, campaign_id=CAMPAIGN_ID, phone="2025550106",
            created_at=FIXED_NOW + timedelta(minutes=10),
        ))
        session.add(CampaignContact(campaign_id=CAMPAIGN_ID, phone="2025550107"))
        session.commit()

    assert _recover(engine, FIXED_NOW.replace(hour=21))["refilled"] == 0
    next_morning = FIXED_NOW + timedelta(days=1)
    assert _recover(engine, next_morning)["refilled"] == 1
    assert [job.contact_id for job in _jobs(engine) if job.kind == "refill"] == [valid]
    with Session(engine) as session:
        assert session.get(CampaignContact, dnc).status == "dnc"
        assert session.get(CampaignContact, withdrawn).status == "pending"
        assert session.exec(select(Call).where(Call.campaign_id == CAMPAIGN_ID)).all() == []

    _settle_without_carrier(engine, _jobs(engine)[-1].id)
    assert _recover(engine, next_morning)["refilled"] == 0


def test_expired_license_holds_pending_and_does_not_auto_resume(engine, monkeypatch):
    _configure(monkeypatch)
    _seed_campaign(engine, status="draft", phones=PHONES[:3])
    _start(engine)

    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    assert _recover(engine)["refilled"] == 0
    first, = _jobs(engine)
    assert first.status == "blocked"
    with Session(engine) as session:
        campaign = session.get(OutboundCampaign, CAMPAIGN_ID)
        assert (campaign.status, campaign.pause_reason) == ("paused", "license")

    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "true")
    get_settings.cache_clear()
    assert _recover(engine)["refilled"] == 0
    assert _jobs(engine)[0].status == "blocked"
    assert _start(engine) == {"requeued": 1, "created": 1}


def test_ambiguous_work_counts_and_refill_scope_survives_retention(engine, monkeypatch):
    _configure(monkeypatch)
    _seed_campaign(engine, status="draft", phones=PHONES[:2])
    _start(engine)
    first, = _jobs(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(CampaignDispatchJob, first.id)
        job.status = "ambiguous"
        session.add(job)
        session.commit()
        assert dispatch.cleanup_dispatch_records(
            session, now=FIXED_NOW + timedelta(days=8),
        )["runs"] == 0
    assert _recover(engine, FIXED_NOW + timedelta(days=8))["refilled"] == 0
    _settle_without_carrier(engine, first.id)
    assert _recover(engine, FIXED_NOW + timedelta(days=8))["refilled"] == 1


def test_two_recovery_sweeps_do_not_fill_the_same_slot(tmp_path, monkeypatch):
    _configure(monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'refill.sqlite'}")
    SQLModel.metadata.create_all(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(Workspace(id=DEMO_WORKSPACE_ID, name="Test", slug="refill-test"))
        session.add(Agent(id=LEAD_AGENT, name="Test"))
        session.add(PhoneNumber(
            id="refill_line", number="2025550111", label="Test",
            agent_id=LEAD_AGENT, status="active",
        ))
        session.commit()
    _seed_campaign(engine, status="draft", phones=PHONES[:3])
    _start(engine)
    first, = _jobs(engine)
    _settle_without_carrier(engine, first.id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(_recover, engine) for _ in range(2)]
        assert sorted(future.result(timeout=10)["refilled"] for future in pending) == [0, 1]
    assert len(_jobs(engine)) == 2
    with Session(engine) as session:
        assert session.exec(select(CampaignAttempt)).all() == []
