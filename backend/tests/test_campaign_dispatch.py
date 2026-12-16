"""Deterministic coverage for durable campaign dispatch.

These tests exercise the service layer directly with a fake carrier, a pinned
clock and the local voice registry. They deliberately do not contact Twilio.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app.campaign_dispatch import (
    CampaignDispatchError,
    CampaignIdempotencyConflict,
    campaign_consent,
    claim_job,
    cleanup_dispatch_records,
    enqueue_dial,
    enqueue_run,
    pause_campaign,
    process_job,
    reconcile_attempt,
    recover_jobs,
    resume_campaign,
    sync_attempt_for_call,
)
from app.carrier import CarrierAmbiguousError, DialResult, TwilioCredentials
from app.core.config import get_settings
from app.core.db import TenantSession
from app.models import (
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    DoNotCallEntry,
    OutboundCampaign,
    PhoneNumber,
    RuntimeSession,
)
from app.voice_registry import (
    VoiceAdmissionError,
    admit_voice_session,
    register_worker,
    release_voice_reservation,
    reserve_voice_capacity,
    reset_local_voice_registry,
)
from tests.conftest import ACME_WORKSPACE_ID, DEMO_WORKSPACE_ID

FIXED_NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
LEAD_AGENT = "lead-qualification-agent"
HOTEL_AGENT = "hotel-reservation-agent"


def _patch_clock(monkeypatch, *, hour: int = 10) -> None:
    now = FIXED_NOW.replace(hour=hour)
    monkeypatch.setattr("app.campaign_dispatch.utcnow", lambda: now)
    monkeypatch.setattr(
        "app.campaign_dispatch._current_hour", lambda session, value: hour
    )


def _seed_campaign(
    engine,
    *,
    workspace_id: str = DEMO_WORKSPACE_ID,
    campaign_id: str = "camp_dispatch",
    agent_id: str = LEAD_AGENT,
    phones: tuple[str, ...] = ("4155551000",),
    max_attempts: int = 3,
    retry_delays: tuple[int, ...] = (0, 0, 0),
    campaign_consent_confirmed: bool = True,
    campaign_consent_source: str = "Web form",
    contact_consent: bool | None = None,
    status: str = "running",
) -> tuple[int, ...]:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        campaign = OutboundCampaign(
            id=campaign_id,
            workspace_id=workspace_id,
            name=f"Dispatch {campaign_id}",
            agent_id=agent_id,
            status=status,
            contacts=len(phones),
            calling_window_start=9,
            calling_window_end=20,
            max_attempts=max_attempts,
            retry_delays_minutes=list(retry_delays),
            consent_confirmed=campaign_consent_confirmed,
            consent_source=campaign_consent_source if campaign_consent_confirmed else "",
            consent_confirmed_at=FIXED_NOW if campaign_consent_confirmed else None,
            consent_confirmed_by="usr_inni" if campaign_consent_confirmed else "",
            start_date=FIXED_NOW,
            created_at=FIXED_NOW,
            updated_at=FIXED_NOW,
        )
        session.add(campaign)
        session.flush()
        contacts = []
        for index, phone in enumerate(phones):
            contact = CampaignContact(
                workspace_id=workspace_id,
                campaign_id=campaign_id,
                phone=phone,
                name=f"Contact {index}",
                status="pending",
                consent_confirmed=contact_consent,
                consent_source="Contact form" if contact_consent else "",
                consent_confirmed_at=FIXED_NOW if contact_consent else None,
                created_at=FIXED_NOW + timedelta(seconds=index),
                updated_at=FIXED_NOW + timedelta(seconds=index),
            )
            session.add(contact)
            contacts.append(contact)
        session.commit()
        return tuple(contact.id for contact in contacts)


def _fake_dialer(seen: list[str] | None = None):
    dialed = seen if seen is not None else []

    def dial(prepared):
        dialed.append(prepared.call.to_number)
        return DialResult(
            provider_call_id=f"CA_dispatch_{len(dialed)}",
            from_number=prepared.number.number,
            to_number=prepared.call.to_number,
        )

    return dial


def test_run_idempotency_replays_and_rejects_changed_payload(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, phones=("4155551100", "4155551101"))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        first = enqueue_run(
            session,
            campaign,
            limit=1,
            idempotency_key="run-key",
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
        assert first.enqueued == 1
        assert first.skipped == 1
        assert first.skip_reasons == {"limit": 1}

        replay = enqueue_run(
            session,
            campaign,
            limit=1,
            idempotency_key="run-key",
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
        assert replay.replayed is True
        assert replay.run.id == first.run.id
        assert replay.job_ids == first.job_ids
        assert (
            session.exec(select(CampaignDispatchJob)).all()
            == session.exec(
                select(CampaignDispatchJob).where(
                    CampaignDispatchJob.run_id == first.run.id
                )
            ).all()
        )

        with pytest.raises(CampaignIdempotencyConflict):
            enqueue_run(
                session,
                campaign,
                limit=2,
                idempotency_key="run-key",
                now=FIXED_NOW,
                publish=lambda *_: True,
            )


def test_dial_idempotency_and_duplicate_active_job(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, phones=("4155551200",))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        first = enqueue_dial(
            session,
            campaign,
            to_number="+1 (415) 555-1200",
            idempotency_key="dial-key",
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
        assert first.enqueued == 1
        assert first.duplicate is False

        replay = enqueue_dial(
            session,
            campaign,
            to_number="4155551200",
            idempotency_key="dial-key",
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
        assert replay.replayed is True
        assert replay.run.id == first.run.id

        # A different key while the contact is already active is a no-op, not a
        # second dial.
        duplicate = enqueue_dial(
            session,
            campaign,
            to_number="+14155551200",
            idempotency_key="dial-key-2",
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
        assert duplicate.duplicate is True
        assert duplicate.enqueued == 0
        assert len(session.exec(select(CampaignDispatchJob)).all()) == 1

        with pytest.raises(CampaignIdempotencyConflict):
            enqueue_dial(
                session,
                campaign,
                to_number="+1 (415) 555-1299",
                idempotency_key="dial-key",
                now=FIXED_NOW,
                publish=lambda *_: True,
            )


def test_concurrent_claims_have_exactly_one_owner(tmp_path, monkeypatch):
    _patch_clock(monkeypatch)
    # The shared in-memory fixture reuses one SQLite connection, which cannot
    # model concurrent writers. A file-backed database gives each claim its own
    # connection so the compare-and-update statement is exercised for real.
    engine = create_engine(
        f"sqlite:///{tmp_path / 'campaign-claims.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            CampaignDispatchJob(
                id="cdj_concurrent",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id="camp_dispatch",
                contact_id=1,
                kind="run",
                status="queued",
                eligible_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.commit()
    job_id = "cdj_concurrent"

    def claim(index: int) -> str | None:
        with Session(engine) as session:
            return claim_job(
                session,
                job_id=job_id,
                workspace_id=DEMO_WORKSPACE_ID,
                worker_id=f"worker-{index}",
                now=FIXED_NOW,
            )

    with ThreadPoolExecutor(max_workers=6) as pool:
        tokens = list(pool.map(claim, range(6)))
    assert sum(token is not None for token in tokens) == 1
    with Session(engine) as session:
        job = session.get(CampaignDispatchJob, job_id)
        assert job is not None
        assert job.status == "claimed"
        assert job.claim_token in tokens


def test_duplicate_broker_delivery_processes_once(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]
    dialed: list[str] = []
    dialer = _fake_dialer(dialed)

    first = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=dialer,
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    second = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=dialer,
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert first["status"] == "accepted"
    assert second["reason"] == "not_claimable"
    assert dialed == ["4155551000"]
    with Session(engine) as session:
        calls = session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).all()
        assert len(calls) == 1
        assert len(session.exec(select(CampaignAttempt)).all()) == 1


def test_consent_evidence_defaults_to_blocked_and_contact_overrides():
    campaign = OutboundCampaign(
        id="camp_consent",
        workspace_id=DEMO_WORKSPACE_ID,
        name="Consent",
        agent_id=LEAD_AGENT,
        consent_confirmed=True,
        consent_source="",
        consent_confirmed_at=None,
    )
    contact = CampaignContact(
        campaign_id="camp_consent",
        phone="4155551300",
        consent_confirmed=None,
    )
    assert campaign_consent(campaign, contact) == (False, "consent_unverified")

    contact.consent_confirmed = True
    contact.consent_source = "Signed form"
    contact.consent_confirmed_at = FIXED_NOW
    assert campaign_consent(campaign, contact) == (True, "")

    contact.consent_confirmed = False
    assert campaign_consent(campaign, contact) == (False, "consent_missing")

    contact.consent_confirmed = True
    contact.consent_withdrawn_at = FIXED_NOW
    assert campaign_consent(campaign, contact) == (False, "consent_withdrawn")

    campaign.consent_confirmed = True
    campaign.consent_source = "Web form"
    campaign.consent_confirmed_at = FIXED_NOW
    assert campaign_consent(campaign, None) == (True, "")
    campaign.consent_withdrawn_at = FIXED_NOW
    assert campaign_consent(campaign, None) == (False, "consent_withdrawn")


def test_consent_withdrawal_and_dnc_are_rechecked_before_dial(engine, monkeypatch):
    _patch_clock(monkeypatch)
    ids = _seed_campaign(engine, phones=("4155551400", "4155551401"))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=5, now=FIXED_NOW, publish=lambda *_: True
        )
        first = session.get(CampaignContact, ids[0])
        second = session.get(CampaignContact, ids[1])
        assert first is not None and second is not None
        first.consent_withdrawn_at = FIXED_NOW
        first.updated_at = FIXED_NOW
        session.add(first)
        session.add(
            DoNotCallEntry(
                workspace_id=DEMO_WORKSPACE_ID,
                phone=second.phone,
                reason="Later request",
                source="Manual",
            )
        )
        session.commit()
    dialed: list[str] = []
    results = [
        process_job(
            job_id,
            DEMO_WORKSPACE_ID,
            engine=engine,
            dialer=_fake_dialer(dialed),
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
        for job_id in enqueued.job_ids
    ]
    assert {result["status"] for result in results} == {"blocked", "cancelled"}
    assert dialed == []
    with Session(engine) as session:
        assert session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).all() == []
        contacts = session.exec(select(CampaignContact).order_by(CampaignContact.id)).all()
        assert contacts[0].status == "pending"
        assert contacts[1].status == "dnc"


def test_pause_blocks_pending_and_claimed_but_not_dialing(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, phones=("4155551500", "4155551501"))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=5, now=FIXED_NOW, publish=lambda *_: True
        )
        first_job = session.get(CampaignDispatchJob, enqueued.job_ids[0])
        assert first_job is not None
        token = claim_job(
            session,
            job_id=first_job.id,
            workspace_id=DEMO_WORKSPACE_ID,
            worker_id="worker-a",
            now=FIXED_NOW,
        )
        assert token is not None
        second_job = session.get(CampaignDispatchJob, enqueued.job_ids[1])
        assert second_job is not None
        second_job.status = "dialing"
        second_job.updated_at = FIXED_NOW
        session.add(second_job)
        session.commit()

        counts = pause_campaign(
            session, campaign, reason="operator", now=FIXED_NOW, commit=True
        )
        # Only queued/claimed work is held. The dialing job is the
        # documented in-flight boundary and stays untouched.
        assert counts == {"jobs": 1}
        assert campaign.status == "paused"
        assert campaign.pause_reason == "operator"
        first_job = session.get(CampaignDispatchJob, enqueued.job_ids[0])
        second_job = session.get(CampaignDispatchJob, enqueued.job_ids[1])
        assert first_job is not None and second_job is not None
        assert first_job.status == "blocked"
        assert first_job.claim_token is None
        # The in-flight boundary is documented: pause cannot pretend a carrier
        # request that may already have left the worker did not happen.
        assert second_job.status == "dialing"

    result = process_job(
        enqueued.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert result["status"] == "blocked"
    with Session(engine) as session:
        assert session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).all() == []


def test_resuming_held_work_rechecks_consent_and_dnc(engine, monkeypatch):
    _patch_clock(monkeypatch)
    ids = _seed_campaign(engine, phones=("4155552500", "4155552501", "4155552502"))
    published: list[str] = []

    def publish(job_id: str, _workspace_id: str) -> bool:
        published.append(job_id)
        return True

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        enqueued = enqueue_run(session, campaign, limit=3, now=FIXED_NOW, publish=lambda *_: True)
        pause_campaign(session, campaign, reason="manual", now=FIXED_NOW)
        withdrawn = session.get(CampaignContact, ids[0])
        withdrawn.consent_withdrawn_at = FIXED_NOW
        session.add(withdrawn)
        session.add(DoNotCallEntry(
            workspace_id=DEMO_WORKSPACE_ID, phone="4155552501", reason="Opted out",
        ))
        session.commit()
        assert resume_campaign(session, campaign, now=FIXED_NOW, publish=publish) == {
            "requeued": 1, "created": 0,
        }
        assert resume_campaign(session, campaign, now=FIXED_NOW, publish=publish) == {
            "requeued": 0, "created": 0,
        }
        assert published == [enqueued.job_ids[2]]

    calls = []
    dialer = _fake_dialer(calls)
    for job_id, expected in zip(enqueued.job_ids[:2], ("blocked", "cancelled"), strict=True):
        result = process_job(
            job_id, DEMO_WORKSPACE_ID, engine=engine, dialer=dialer, now=FIXED_NOW,
        )
        assert result["status"] == expected
    assert calls == []


def test_resume_finishes_when_all_held_contacts_are_permanently_ineligible(engine, monkeypatch):
    _patch_clock(monkeypatch)
    ids = _seed_campaign(engine, phones=("4155552600", "4155552601", "4155552602"))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        run = enqueue_run(session, campaign, limit=3, now=FIXED_NOW, publish=lambda *_: True)
        pause_campaign(session, campaign, reason="manual", now=FIXED_NOW)

        dnc = session.get(CampaignContact, ids[0])
        dnc.consent_withdrawn_at = FIXED_NOW
        session.add(DoNotCallEntry(
            workspace_id=DEMO_WORKSPACE_ID, phone=dnc.phone, reason="Opted out",
        ))
        invalid = session.get(CampaignContact, ids[1])
        invalid.phone = "123"
        exhausted = session.get(CampaignContact, ids[2])
        exhausted.status = "dialed"
        exhausted.attempts = campaign.max_attempts
        exhausted.next_attempt_at = FIXED_NOW + timedelta(minutes=30)
        exhausted.last_outcome = "No answer"
        session.add_all([dnc, invalid, exhausted])
        session.commit()

        published: list[str] = []
        assert resume_campaign(
            session, campaign, now=FIXED_NOW,
            publish=lambda job_id, _: published.append(job_id) or True,
        ) == {"requeued": 0, "created": 0}
        assert campaign.status == "completed"
        assert [dnc.status, invalid.status, exhausted.status] == ["dnc", "failed", "completed"]
        assert exhausted.last_outcome == "No answer"
        assert exhausted.next_attempt_at is None
        jobs = [session.get(CampaignDispatchJob, job_id) for job_id in run.job_ids]
        assert [job.status for job in jobs] == ["cancelled"] * 3
        assert [job.pause_reason for job in jobs] == ["dnc", "destination_invalid", "attempt_limit"]
        assert session.exec(select(CampaignAttempt)).all() == []
        assert published == []
        with pytest.raises(CampaignDispatchError, match="no remaining contacts"):
            resume_campaign(session, campaign, now=FIXED_NOW)

    seen: list[str] = []
    for job_id in run.job_ids:
        process_job(
            job_id, DEMO_WORKSPACE_ID, engine=engine, now=FIXED_NOW, dialer=_fake_dialer(seen),
        )
    assert seen == []


def test_cleanup_keeps_paused_dispatch_and_its_deadline(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        run = enqueue_run(session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True)
        job = session.get(CampaignDispatchJob, run.job_ids[0])
        due = FIXED_NOW + timedelta(days=3)
        job.eligible_at = due
        session.add(job)
        pause_campaign(session, campaign, reason="manual", now=FIXED_NOW)
        counts = cleanup_dispatch_records(
            session, now=FIXED_NOW + timedelta(days=2), record_retention_days=1,
        )
        assert counts["jobs"] == 0
        session.refresh(job)
        assert job.status == "blocked"
        assert job.eligible_at.replace(tzinfo=UTC) == due

def test_license_expiry_blocks_and_renewal_requires_explicit_resume(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]

    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "false")
    get_settings.cache_clear()
    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert result["status"] == "blocked"
    assert result["reason"] == "license"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        job = session.get(CampaignDispatchJob, job_id)
        assert campaign is not None and job is not None
        assert campaign.status == "paused"
        assert campaign.pause_reason == "license"
        assert job.status == "blocked"

    monkeypatch.setenv("ONEONE_LICENSE_DEV_MODE", "true")
    get_settings.cache_clear()
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        # Renewal does not auto-resume.
        assert campaign.status == "paused"
        resumed = resume_campaign(
            session, campaign, now=FIXED_NOW, requested_by="usr_inni",
            publish=lambda *_: True,
        )
        assert resumed["requeued"] == 1
    dialed: list[str] = []
    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(dialed),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert result["status"] == "accepted"
    assert dialed == ["4155551000"]


def test_retry_delay_and_attempt_limit_are_persisted(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, max_attempts=2, retry_delays=(30, 60))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]
    dialed: list[str] = []
    dialer = _fake_dialer(dialed)
    first = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=dialer,
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert first["status"] == "accepted"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).one()
        call.status = "completed"
        call.outcome = "No answer"
        call.last_carrier_event_at = FIXED_NOW
        session.add(call)
        sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        session.commit()
        contact = session.exec(select(CampaignContact)).one()
        assert contact.attempts == 1
        assert contact.next_attempt_at is not None
        assert contact.next_attempt_at.replace(tzinfo=UTC) == FIXED_NOW + timedelta(
            minutes=30
        )
        retry = session.exec(
            select(CampaignDispatchJob).where(CampaignDispatchJob.status == "queued")
        ).one()
        assert retry.eligible_at.replace(tzinfo=UTC) == FIXED_NOW + timedelta(
            minutes=30
        )
        retry_id = retry.id

    early = process_job(
        retry_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=dialer,
        now=FIXED_NOW + timedelta(minutes=5),
        publish=lambda *_: True,
    )
    # The retry is not claimable until its persisted delay elapses, so the
    # worker never reaches the carrier early.
    assert early["status"] == "queued"
    assert early["reason"] == "not_claimed"
    assert len(dialed) == 1

    later = FIXED_NOW + timedelta(minutes=31)
    second = process_job(
        retry_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=dialer,
        now=later,
        publish=lambda *_: True,
    )
    assert second["status"] == "accepted"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(
            select(Call)
            .where(Call.campaign_id == "camp_dispatch")
            .order_by(Call.started_at.desc())
        ).first()
        assert call is not None
        call.status = "completed"
        call.outcome = "No answer"
        call.last_carrier_event_at = later
        session.add(call)
        sync_attempt_for_call(session, call, received_at=later)
        session.commit()
        contact = session.exec(select(CampaignContact)).one()
        assert contact.attempts == 2
        assert contact.status == "completed"
        assert session.exec(
            select(CampaignDispatchJob).where(CampaignDispatchJob.status == "queued")
        ).all() == []


def test_ambiguous_timeout_holds_capacity_until_reconciled(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, phones=("4155551600",), max_attempts=2, retry_delays=(0, 0))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]

    def ambiguous(_prepared):
        raise CarrierAmbiguousError("carrier timed out after sending")

    result = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=ambiguous,
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert result["status"] == "ambiguous"
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        attempt = session.exec(select(CampaignAttempt)).one()
        job = session.get(CampaignDispatchJob, job_id)
        contact = session.exec(select(CampaignContact)).one()
        call = session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).one()
        assert attempt.status == "ambiguous"
        assert job is not None and job.status == "ambiguous"
        assert contact.status == "ambiguous"
        assert call.carrier_request_state == "ambiguous"
        assert call.voice_reservation_id
        attempt_id = attempt.id

    # Ambiguous work is never retried automatically, even after its lease.
    with Session(engine) as session:
        job = session.get(CampaignDispatchJob, job_id)
        assert job is not None
        job.lease_expires_at = FIXED_NOW - timedelta(seconds=1)
        session.add(job)
        session.commit()
    counts = recover_jobs(engine, now=FIXED_NOW, publish=lambda *_: True)
    assert counts["ambiguous"] == 0
    assert counts["requeued"] == 0

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        attempt = session.get(CampaignAttempt, attempt_id)
        assert attempt is not None
        reconciled = reconcile_attempt(
            session,
            attempt,
            resolution="no_call",
            note="Twilio call list has no matching call",
            actor="usr_inni",
            now=FIXED_NOW + timedelta(minutes=2),
        )
        assert reconciled["status"] == "terminal"
        assert reconciled["next_job_id"]
        retry = session.get(CampaignDispatchJob, reconciled["next_job_id"])
        assert retry is not None and retry.status == "queued"


def test_reconcile_call_placed_and_cancelled(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, phones=("4155551700", "4155551701"))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=5, now=FIXED_NOW, publish=lambda *_: True
        )
    for job_id in enqueued.job_ids:
        process_job(
            job_id,
            DEMO_WORKSPACE_ID,
            engine=engine,
            dialer=lambda _prepared: (_ for _ in ()).throw(
                CarrierAmbiguousError("timeout")
            ),
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        attempts = session.exec(
            select(CampaignAttempt).order_by(CampaignAttempt.id)
        ).all()
        placed = reconcile_attempt(
            session,
            attempts[0],
            resolution="call_placed",
            provider_call_id="CA_operator_found",
            actor="usr_inni",
            now=FIXED_NOW,
        )
        cancelled = reconcile_attempt(
            session,
            attempts[1],
            resolution="cancelled",
            actor="usr_inni",
            now=FIXED_NOW,
        )
        assert placed["status"] == "accepted"
        assert cancelled["status"] == "cancelled"
        attempts = session.exec(select(CampaignAttempt).order_by(CampaignAttempt.id)).all()
        assert attempts[0].status == "accepted"
        assert attempts[0].provider_call_id == "CA_operator_found"
        assert attempts[1].status == "terminal"
        contacts = session.exec(select(CampaignContact).order_by(CampaignContact.id)).all()
        assert contacts[0].status == "dialed"
        assert contacts[1].status == "completed"

    # A resolved attempt is no longer reconcilable.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        attempt = session.get(CampaignAttempt, attempts[0].id)
        assert attempt is not None
        with pytest.raises(CampaignDispatchError) as excinfo:
            reconcile_attempt(session, attempt, resolution="cancelled", now=FIXED_NOW)
        assert excinfo.value.code == "attempt_not_reconcilable"


def test_callback_before_response_and_duplicate_reordered_callbacks(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]
    process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).one()
        attempt = session.exec(select(CampaignAttempt)).one()
        # Simulate a crash before the dial response was applied: the call row
        # exists, but there is no carrier evidence yet.
        call.provider_call_id = ""
        call.carrier_request_state = "pending"
        call.status = "in_progress"
        call.outcome = "Ringing"
        call.last_carrier_event_at = None
        session.add(call)
        attempt.status = "dialing"
        attempt.provider_call_id = ""
        attempt.accepted_at = None
        session.add(attempt)
        job = session.get(CampaignDispatchJob, job_id)
        assert job is not None
        job.status = "dialing"
        job.lease_expires_at = FIXED_NOW + timedelta(seconds=120)
        session.add(job)
        contact = session.exec(select(CampaignContact)).one()
        contact.status = "dialing"
        session.add(contact)
        session.commit()
        assert sync_attempt_for_call(session, call, received_at=FIXED_NOW) == "pending"
        # A signed callback proves carrier ownership even before the dial
        # response is applied.
        call.provider_call_id = "CA_early"
        call.carrier_request_state = "accepted"
        call.outcome = "In progress"
        call.last_carrier_event_at = FIXED_NOW + timedelta(seconds=1)
        session.add(call)
        session.commit()
        assert sync_attempt_for_call(session, call, received_at=FIXED_NOW) == "accepted"
        assert attempt.status == "accepted"
        job = session.get(CampaignDispatchJob, job_id)
        assert job is not None and job.status == "accepted"

        # Terminal callback wins and schedules a retry.
        call.status = "completed"
        call.outcome = "No answer"
        call.last_carrier_event_at = FIXED_NOW + timedelta(seconds=5)
        session.add(call)
        session.commit()
        outcome = sync_attempt_for_call(session, call, received_at=FIXED_NOW)
        assert outcome.startswith("terminal:")
        retry_id = outcome.split(":", 1)[1]
        attempt = session.exec(select(CampaignAttempt)).one()
        assert attempt.status == "terminal"

        # Duplicate terminal and late active callbacks do not reopen or
        # duplicate retry work.
        assert sync_attempt_for_call(session, call, received_at=FIXED_NOW) == "terminal"
        call.status = "in_progress"
        call.outcome = "In progress"
        session.add(call)
        session.commit()
        assert sync_attempt_for_call(session, call, received_at=FIXED_NOW) == "terminal"
        jobs = session.exec(select(CampaignDispatchJob)).all()
        assert len(jobs) == 2
        retry = session.get(CampaignDispatchJob, retry_id)
        assert retry is not None and retry.status == "queued"


@pytest.mark.parametrize("paused", [False, True])
def test_worker_death_before_during_and_after_carrier_request(engine, monkeypatch, paused):
    _patch_clock(monkeypatch)
    _seed_campaign(engine, phones=("4155551800", "4155551801", "4155551802"))

    def prepare(job_id: str, contact_index: int, call_kwargs: dict) -> None:
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            job = session.get(CampaignDispatchJob, job_id)
            contact = session.exec(
                select(CampaignContact).order_by(CampaignContact.id)
            ).all()[contact_index]
            assert job is not None and contact is not None
            attempt = CampaignAttempt(
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=job.campaign_id,
                contact_id=contact.id,
                job_id=job.id,
                attempt_number=1,
                status="dialing",
                outcome="Dialing",
                dialed_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
            session.add(attempt)
            session.flush()
            job.status = "dialing"
            job.attempt_id = attempt.id
            job.lease_expires_at = FIXED_NOW - timedelta(seconds=1)
            contact.status = "dialing"
            contact.attempts = 1
            contact.updated_at = FIXED_NOW
            session.add(job)
            session.add(contact)
            call = None
            if call_kwargs:
                call = Call(
                    id=f"call_{contact.phone}",
                    workspace_id=DEMO_WORKSPACE_ID,
                    phone_number_id="pn_02",
                    agent_id=LEAD_AGENT,
                    direction="outbound",
                    from_number="+1 (646) 555-0192",
                    to_number=contact.phone,
                    status="in_progress",
                    outcome="Dialing",
                    campaign_id=job.campaign_id,
                    campaign_attempt_id=attempt.id,
                    voice_reservation_id=f"rt_{contact.phone}",
                    created_at=FIXED_NOW,
                    **call_kwargs,
                )
                session.add(call)
                reserve_voice_capacity(
                    call.voice_reservation_id,
                    DEMO_WORKSPACE_ID,
                    workspace_limit=10,
                    installation_limit=10,
                    lease_seconds=60,
                )
            session.commit()

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=5, now=FIXED_NOW, publish=lambda *_: True
        )
    before, during, after = enqueued.job_ids
    # Worker died before the call row was committed: safe to requeue.
    prepare(before, 0, {})
    # Worker died after committing the call row but before carrier evidence:
    # conservatively ambiguous.
    prepare(during, 1, {"carrier_request_state": "pending"})
    # Carrier evidence proves the call exists: reconcile as accepted.
    prepare(
        after,
        2,
        {"carrier_request_state": "accepted", "provider_call_id": "CA_after"},
    )

    if paused:
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            campaign = session.get(OutboundCampaign, "camp_dispatch")
            pause_campaign(session, campaign, reason="manual", now=FIXED_NOW)

    counts = recover_jobs(engine, now=FIXED_NOW, publish=lambda *_: True)
    assert counts["requeued"] == (0 if paused else 1)
    assert counts["ambiguous"] == 1
    assert counts["reconciled"] == 1

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        before_job = session.get(CampaignDispatchJob, before)
        during_job = session.get(CampaignDispatchJob, during)
        after_job = session.get(CampaignDispatchJob, after)
        assert before_job is not None and before_job.status == ("blocked" if paused else "queued")
        assert during_job is not None and during_job.status == "ambiguous"
        assert after_job is not None and after_job.status == "accepted"
        attempts = session.exec(
            select(CampaignAttempt).order_by(CampaignAttempt.id)
        ).all()
        assert [attempt.status for attempt in attempts] == [
            "cancelled",
            "ambiguous",
            "accepted",
        ]
        contacts = session.exec(
            select(CampaignContact).order_by(CampaignContact.id)
        ).all()
        assert contacts[0].status == "pending"
        assert contacts[0].attempts == 0
        assert contacts[1].status == "ambiguous"
        assert contacts[2].status == "dialed"

        if paused:
            campaign = session.get(OutboundCampaign, "camp_dispatch")
            assert resume_campaign(
                session, campaign, now=FIXED_NOW, publish=lambda *_: True,
            ) == {"requeued": 1, "created": 0}
            assert during_job.status == "ambiguous"
            assert after_job.status == "accepted"


def test_capacity_is_shared_with_browser_and_transferred_to_worker(
    engine, monkeypatch
):
    _patch_clock(monkeypatch)
    monkeypatch.setenv("ONEONE_VOICE_WORKSPACE_MAX_SESSIONS", "1")
    get_settings.cache_clear()
    reset_local_voice_registry()
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]

    reserve_voice_capacity(
        "rt_browser",
        DEMO_WORKSPACE_ID,
        workspace_limit=1,
        installation_limit=10,
        lease_seconds=60,
    )
    blocked = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert blocked["status"] == "queued"
    assert blocked["reason"] in {"workspace_capacity", "capacity_workspace_capacity"}
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).all() == []
        job = session.get(CampaignDispatchJob, job_id)
        assert job is not None and job.status == "queued"

    release_voice_reservation("rt_browser", DEMO_WORKSPACE_ID)
    accepted = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(),
        now=FIXED_NOW + timedelta(seconds=16),
        publish=lambda *_: True,
    )
    assert accepted["status"] == "accepted"

    # A reservation transfers to worker ownership without counting twice.
    register_worker("worker_capacity", "ws://worker/internal/voice", 2)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).one()
        assert call.voice_reservation_id
        admission = admit_voice_session(
            call.voice_reservation_id,
            DEMO_WORKSPACE_ID,
            workspace_limit=1,
            installation_limit=10,
            lease_seconds=60,
        )
        assert admission.worker_id == "worker_capacity"
    with pytest.raises(VoiceAdmissionError, match="workspace_capacity"):
        reserve_voice_capacity(
            "rt_second",
            DEMO_WORKSPACE_ID,
            workspace_limit=1,
            installation_limit=10,
            lease_seconds=60,
        )


def test_shared_outbound_setup_binds_one_runtime_and_pinned_release(
    engine, monkeypatch
):
    from app.models import Agent
    from app.publication import AgentPublication, AgentRelease, capture_config

    _patch_clock(monkeypatch)
    monkeypatch.setattr(
        "app.outbound_calls.resolve_outbound_credentials",
        lambda session, number: TwilioCredentials(
            account_sid="AC" + "1" * 32,
            auth_token="test-token",
            source="workspace",
            workspace_id=DEMO_WORKSPACE_ID,
        ),
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        agent = session.get(Agent, HOTEL_AGENT)
        assert agent is not None
        snapshot = capture_config(session, agent)
        session.add(
            AgentRelease(
                id="rel_campaign",
                workspace_id=DEMO_WORKSPACE_ID,
                agent_id=HOTEL_AGENT,
                label="campaign",
                digest="0" * 64,
                snapshot=snapshot,
                created_by="usr_inni",
                created_at=FIXED_NOW,
            )
        )
        session.commit()
        session.add(
            AgentPublication(
                agent_id=HOTEL_AGENT,
                workspace_id=DEMO_WORKSPACE_ID,
                release_id="rel_campaign",
            )
        )
        session.commit()

    _seed_campaign(engine, agent_id=HOTEL_AGENT, phones=("4155551900",))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]

    def dial(prepared):
        return DialResult(
            provider_call_id="CA_campaign_runtime",
            from_number=prepared.number.number,
            to_number=prepared.call.to_number,
            account_sid="AC" + "1" * 32,
        )

    assert process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=dial,
        now=FIXED_NOW,
        publish=lambda *_: True,
    )["status"] == "accepted"

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        call = session.exec(
            select(Call).where(Call.campaign_id == "camp_dispatch")
        ).one()
        runtime = session.get(RuntimeSession, call.runtime_session_id)
        assert runtime is not None
        assert runtime.release_id == "rel_campaign"
        assert runtime.channel == "Phone"
        assert call.conversation_id == runtime.conversation_id
        assert call.voice_reservation_id == runtime.id
        assert (
            len(
                session.exec(
                    select(RuntimeSession).where(
                        RuntimeSession.conversation_id == call.conversation_id
                    )
                ).all()
            )
            == 1
        )


def test_campaign_retention_and_cross_workspace_isolation(engine, monkeypatch):
    _patch_clock(monkeypatch)
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(
            OutboundCampaign(
                id="camp_acme",
                workspace_id=ACME_WORKSPACE_ID,
                name="Acme dispatch",
                agent_id="lead-qualification-agent",
                status="running",
                consent_confirmed=True,
                consent_source="Web form",
                consent_confirmed_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            PhoneNumber(
                id="pn_acme",
                workspace_id=ACME_WORKSPACE_ID,
                number="+1 (628) 555-0140",
                label="Acme dispatch line",
                provider="Twilio",
                status="active",
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            CampaignContact(
                workspace_id=ACME_WORKSPACE_ID,
                campaign_id="camp_acme",
                phone="4155552000",
                status="pending",
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.commit()
        campaign = session.get(OutboundCampaign, "camp_acme")
        assert campaign is not None
        enqueued = enqueue_run(
            session, campaign, limit=1, now=FIXED_NOW, publish=lambda *_: True
        )
    job_id = enqueued.job_ids[0]

    rejected = process_job(
        job_id,
        DEMO_WORKSPACE_ID,
        engine=engine,
        dialer=_fake_dialer(),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert rejected == {"status": "rejected", "reason": "job_not_found"}
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.exec(select(CampaignDispatchJob)).all() == []
        assert session.exec(
            select(Call).where(Call.campaign_id == "camp_acme")
        ).all() == []
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        job = session.get(CampaignDispatchJob, job_id)
        assert job is not None and job.status == "queued"


def test_legacy_consent_and_destination_validation(engine, monkeypatch):
    _patch_clock(monkeypatch)
    # Legacy campaign rows were backfilled by the migration with an auditable
    # source and timestamp; a bare boolean is not enough evidence.
    _seed_campaign(
        engine,
        campaign_consent_source="",
        phones=("4155552100", "12345"),
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        campaign = session.get(OutboundCampaign, "camp_dispatch")
        assert campaign is not None
        # Simulate the migration's legacy backfill.
        campaign.consent_source = "legacy_campaign_flag"
        campaign.consent_confirmed_at = FIXED_NOW
        session.add(campaign)
        session.commit()
        enqueued = enqueue_run(
            session, campaign, limit=5, now=FIXED_NOW, publish=lambda *_: True
        )
        assert enqueued.enqueued == 1
        assert enqueued.skip_reasons == {"destination_invalid": 1}


def test_recovered_preparation_cannot_issue_stale_dial(engine, monkeypatch):
    import app.campaign_dispatch as dispatch

    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    original = dispatch.prepare_outbound_call

    def delayed_prepare(*args, **kwargs):
        recover_jobs(engine, now=FIXED_NOW + timedelta(hours=1), publish=lambda *_: True)
        return original(*args, **kwargs)

    monkeypatch.setattr(dispatch, "prepare_outbound_call", delayed_prepare)
    calls = []
    process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=_fake_dialer(calls),
        publish=lambda *_: True,
    )
    assert calls == []


def test_worker_pool_bounds_ringing_reservations(monkeypatch):
    monkeypatch.setenv("ONEONE_VOICE_WORKER_ENABLED", "true")
    get_settings.cache_clear()
    reset_local_voice_registry()
    register_worker("only_worker", "ws://worker/internal", 1)
    reserve_voice_capacity(
        "one", DEMO_WORKSPACE_ID, workspace_limit=2, installation_limit=10, lease_seconds=60
    )
    with pytest.raises(VoiceAdmissionError) as error:
        reserve_voice_capacity(
            "two", DEMO_WORKSPACE_ID, workspace_limit=2, installation_limit=10, lease_seconds=60
        )
    assert error.value.reason == "worker_capacity"


def test_terminal_callback_survives_ambiguous_dial_response(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )

    def callback_then_timeout(prepared):
        # Access the call as the real dialer does before the network request.
        call_id = prepared.call.id
        _ = prepared.call.to_number
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            call = session.get(Call, call_id)
            call.status = "completed"
            call.outcome = "Completed"
            call.provider_call_id = "CA_completed_first"
            call.last_carrier_event_at = FIXED_NOW
            session.add(call)
            sync_attempt_for_call(session, call, received_at=FIXED_NOW)
            session.commit()
        raise CarrierAmbiguousError("response lost")

    process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=callback_then_timeout,
        publish=lambda *_: True,
    )
    with Session(engine) as session:
        attempt = session.exec(select(CampaignAttempt)).one()
        assert attempt.status == "terminal"
        assert session.get(CampaignDispatchJob, run.job_ids[0]).status == "terminal"


def test_capacity_aborts_do_not_exhaust_call_attempts(engine, monkeypatch):
    import app.campaign_dispatch as dispatch
    from app.outbound_calls import OutboundSetupError

    _patch_clock(monkeypatch)
    (contact_id,) = _seed_campaign(engine, max_attempts=3)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    original = dispatch.prepare_outbound_call

    def unavailable(*args, **kwargs):
        raise OutboundSetupError("busy", reason="workspace_capacity", retryable=True)

    monkeypatch.setattr(dispatch, "prepare_outbound_call", unavailable)
    for index in range(4):
        result = process_job(
            run.job_ids[0],
            DEMO_WORKSPACE_ID,
            engine=engine,
            now=FIXED_NOW + timedelta(hours=index),
            publish=lambda *_: True,
        )
        assert result["status"] == "queued"
        with Session(engine) as session:
            assert session.get(CampaignContact, contact_id).attempts == 0
    monkeypatch.setattr(dispatch, "prepare_outbound_call", original)
    calls = []
    process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW + timedelta(hours=4),
        dialer=_fake_dialer(calls),
        publish=lambda *_: True,
    )
    assert len(calls) == 1
    with Session(engine) as session:
        assert session.get(CampaignContact, contact_id).attempts == 1


def test_unsent_carrier_failure_preserves_attempt_call_link(engine, monkeypatch):
    from app.carrier import CarrierUnavailableError

    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )

    def unavailable(prepared):
        raise CarrierUnavailableError("Unavailable before send")

    result = process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=unavailable,
        publish=lambda *_: True,
    )
    assert result["status"] == "blocked"
    with Session(engine) as session:
        attempt = session.exec(select(CampaignAttempt)).one()
        assert attempt.status == "cancelled"
        assert session.get(Call, attempt.call_id).status == "failed"


def test_live_worker_cannot_be_reconciled_into_another_dial(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )

    def pending(prepared):
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            attempt = session.get(CampaignAttempt, prepared.call.campaign_attempt_id)
            with pytest.raises(CampaignDispatchError) as error:
                reconcile_attempt(session, attempt, resolution="no_call", now=FIXED_NOW)
            assert error.value.code == "dispatch_in_progress"
        return _fake_dialer()(prepared)

    result = process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=pending,
        publish=lambda *_: True,
    )
    assert result["status"] == "accepted"


def test_contact_deleted_during_preparation_cannot_dial(engine, monkeypatch):
    import app.campaign_dispatch as dispatch

    _patch_clock(monkeypatch)
    (contact_id,) = _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    original = dispatch.prepare_outbound_call

    def deleted_prepare(*args, **kwargs):
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            session.delete(session.exec(select(CampaignAttempt)).one())
            session.flush()
            session.delete(session.get(CampaignDispatchJob, run.job_ids[0]))
            session.flush()
            session.delete(session.get(CampaignContact, contact_id))
            session.commit()
        return original(*args, **kwargs)

    monkeypatch.setattr(dispatch, "prepare_outbound_call", deleted_prepare)
    calls = []
    result = process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=_fake_dialer(calls),
        publish=lambda *_: True,
    )
    assert result == {"status": "cancelled", "reason": "claim_invalidated"}
    assert calls == []
    with Session(engine) as session:
        call = session.exec(select(Call).where(Call.campaign_id == "camp_dispatch")).one()
        assert call.status == "failed"
        assert not release_voice_reservation(call.voice_reservation_id, call.workspace_id)


def test_recovered_setup_error_cannot_invalidate_replacement_claim(engine, monkeypatch):
    import app.campaign_dispatch as dispatch
    from app.outbound_calls import OutboundSetupError

    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    replacement_token = None

    def delayed_failure(*args, **kwargs):
        nonlocal replacement_token
        later = FIXED_NOW + timedelta(hours=1)
        recover_jobs(engine, now=later, publish=lambda *_: True)
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            replacement_token = claim_job(
                session,
                job_id=run.job_ids[0],
                workspace_id=DEMO_WORKSPACE_ID,
                worker_id="replacement",
                now=later,
            )
            assert replacement_token
        raise OutboundSetupError("Busy", reason="workspace_capacity", retryable=True)

    monkeypatch.setattr(dispatch, "prepare_outbound_call", delayed_failure)
    process_job(
        run.job_ids[0], DEMO_WORKSPACE_ID, engine=engine, now=FIXED_NOW, publish=lambda *_: True
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        job = session.get(CampaignDispatchJob, run.job_ids[0])
        assert job.status == "claimed"
        assert job.claim_token == replacement_token
        assert session.get(CampaignContact, job.contact_id).attempts == 0


@pytest.mark.parametrize(
    "callback_status,expected", [("completed", "terminal"), ("in_progress", "accepted")]
)
def test_callback_between_timeout_and_ambiguity_marking_wins(
    engine, monkeypatch, callback_status, expected
):
    import app.campaign_dispatch as dispatch

    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    original = dispatch._mark_ambiguous

    def callback_first(session, **kwargs):
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as callback_session:
            call = callback_session.get(Call, kwargs["call"].id)
            call.status = callback_status
            call.outcome = "Completed" if callback_status == "completed" else "Ringing"
            call.provider_call_id = "CA_late_callback"
            call.carrier_request_state = "accepted"
            call.last_carrier_event_at = FIXED_NOW
            callback_session.add(call)
            sync_attempt_for_call(callback_session, call, received_at=FIXED_NOW)
            callback_session.commit()
        return original(session, **kwargs)

    def timeout(prepared):
        raise CarrierAmbiguousError("response lost")

    monkeypatch.setattr(dispatch, "_mark_ambiguous", callback_first)
    process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=timeout,
        publish=lambda *_: True,
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.exec(select(CampaignAttempt)).one().status == expected
        assert session.get(CampaignDispatchJob, run.job_ids[0]).status == expected


def test_terminal_callback_releases_capacity_after_contact_history_deletion(engine, monkeypatch):
    _patch_clock(monkeypatch)
    _seed_campaign(engine)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        run = enqueue_run(
            session,
            session.get(OutboundCampaign, "camp_dispatch"),
            limit=1,
            now=FIXED_NOW,
            publish=lambda *_: True,
        )
    process_job(
        run.job_ids[0],
        DEMO_WORKSPACE_ID,
        engine=engine,
        now=FIXED_NOW,
        dialer=_fake_dialer(),
        publish=lambda *_: True,
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        attempt = session.exec(select(CampaignAttempt)).one()
        call = session.get(Call, attempt.call_id)
        session.delete(attempt)
        session.flush()
        session.delete(session.get(CampaignDispatchJob, run.job_ids[0]))
        session.flush()
        session.delete(
            session.exec(
                select(CampaignContact).where(CampaignContact.campaign_id == "camp_dispatch")
            ).one()
        )
        session.commit()
        call.status = "completed"
        call.outcome = "Completed"
        session.add(call)
        assert sync_attempt_for_call(session, call, received_at=FIXED_NOW) == "missing"
        session.commit()
        assert not release_voice_reservation(call.voice_reservation_id, call.workspace_id)
