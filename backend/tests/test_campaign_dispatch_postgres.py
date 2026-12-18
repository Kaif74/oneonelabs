"""Concurrent campaign completion against a disposable PostgreSQL schema."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from queue import Queue
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlmodel import Session, SQLModel, select

from app import campaign_dispatch, webhook_delivery
from app.core.db import TenantSession
from app.models import (
    Agent,
    Call,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    OutboundCampaign,
    PhoneNumber,
    Workspace,
)

NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
TEST_DB = os.environ.get("ONEONE_TEST_POSTGRES_URL")


@pytest.fixture
def callback_postgres():
    if not TEST_DB:
        pytest.skip("set ONEONE_TEST_POSTGRES_URL for concurrent PostgreSQL callback checks")
    base = create_engine(TEST_DB)
    assert base.dialect.name == "postgresql"
    schema = "campaign_callback_" + uuid4().hex
    with base.begin() as connection:
        connection.execute(CreateSchema(schema))
    engine = base.execution_options(schema_translate_map={None: schema})
    tables = [
        Workspace, Agent, PhoneNumber, OutboundCampaign, CampaignContact,
        CampaignDispatchRun, CampaignDispatchJob, CampaignAttempt, Call,
    ]
    try:
        SQLModel.metadata.create_all(engine, tables=[model.__table__ for model in tables])
        yield engine
    finally:
        with base.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        base.dispose()


def _seed_callbacks(engine, consent_hold: bool):
    with Session(engine) as session:
        session.add(Workspace(id="ws", name="Test", slug="test"))
        session.flush()
        session.add(Agent(id="agent", workspace_id="ws", name="Agent"))
        session.flush()
        session.add(PhoneNumber(
            id="line", workspace_id="ws", agent_id="agent", number="2025550101", label="Test",
        ))
        session.add(OutboundCampaign(
            id="campaign", workspace_id="ws", agent_id="agent", name="Callback race",
            status="running", completed=2, contacts=3 if consent_hold else 2,
            consent_confirmed=True, consent_source="Test evidence", consent_confirmed_at=NOW,
        ))
        session.flush()
        for suffix in ("1", "2", "3") if consent_hold else ("1", "2"):
            held = suffix == "3"
            contact = CampaignContact(
                workspace_id="ws", campaign_id="campaign", phone=f"202555010{suffix}",
                status="pending" if held else "dialed", attempts=0 if held else 1,
                consent_withdrawn_at=NOW if held else None,
            )
            session.add(contact)
            session.flush()
            job = CampaignDispatchJob(
                id=f"job{suffix}", workspace_id="ws", campaign_id="campaign",
                contact_id=contact.id, status="blocked" if held else "accepted",
                pause_reason="consent_withdrawn" if held else "",
            )
            session.add(job)
            session.flush()
            if held:
                continue
            attempt = CampaignAttempt(
                workspace_id="ws", campaign_id="campaign", contact_id=contact.id,
                job_id=job.id, status="accepted", attempt_number=1,
            )
            session.add(attempt)
            session.flush()
            job.attempt_id = attempt.id
            session.add(job)
            session.add(Call(
                id=f"call{suffix}", workspace_id="ws", phone_number_id="line",
                agent_id="agent", direction="outbound", status="in_progress",
                campaign_id="campaign", campaign_attempt_id=attempt.id,
            ))
        session.commit()


@pytest.mark.parametrize("consent_hold", [False, True])
def test_concurrent_final_callbacks_reconcile_campaign(
    callback_postgres, monkeypatch, consent_hold,
):
    engine = callback_postgres
    _seed_callbacks(engine, consent_hold)
    emitted = []
    monkeypatch.setattr(
        webhook_delivery, "enqueue_lifecycle",
        lambda _session, event, *_args: emitted.append(event),
    )

    first_checked = Event()
    release_first = Event()
    second_returned = Event()
    second_pid: Queue[int] = Queue()
    original = campaign_dispatch.maybe_complete_campaign

    def coordinate(session, campaign, **kwargs):
        if session.info["first_callback"]:
            outcome = original(session, campaign, **kwargs)
            first_checked.set()
            assert release_first.wait(10), "first callback was not released"
            return outcome
        second_pid.put(session.exec(select(func.pg_backend_pid())).one())
        result = original(session, campaign, **kwargs)
        second_returned.set()
        return result

    monkeypatch.setattr(campaign_dispatch, "maybe_complete_campaign", coordinate)

    def callback(call_id, first):
        with TenantSession(engine, workspace_id="ws") as session:
            session.info["first_callback"] = first
            call = session.get(Call, call_id, with_for_update=True)
            # Retry insertion can hold this foreign-key lock concurrently. A
            # plain FOR UPDATE on the campaign would block the second callback.
            session.exec(
                select(OutboundCampaign.id)
                .where(OutboundCampaign.id == "campaign")
                .with_for_update(read=True, key_share=True)
            ).one()
            call.status = "completed"
            call.outcome = "Connected"
            outcome = campaign_dispatch.sync_attempt_for_call(session, call, received_at=NOW)
            session.commit()
            return outcome

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(callback, "call1", True)
        try:
            assert first_checked.wait(10)
            second = pool.submit(callback, "call2", False)
            pid = second_pid.get(timeout=10)
            deadline = time.monotonic() + 5
            blocked = False
            with engine.connect() as observer:
                while time.monotonic() < deadline and not second_returned.is_set():
                    blockers = observer.exec_driver_sql(
                        "SELECT pg_blocking_pids(%s)", (pid,),
                    ).scalar_one()
                    if blockers:
                        blocked = True
                        break
                    time.sleep(0.025)
        finally:
            release_first.set()
        assert first.result(timeout=10) == second.result(timeout=10) == "terminal"

    with Session(engine) as session:
        campaign = session.get(OutboundCampaign, "campaign")
        assert campaign.status == ("paused" if consent_hold else "completed")
        if consent_hold:
            assert campaign.pause_reason == "consent_required"
            assert session.get(CampaignDispatchJob, "job3").status == "blocked"
    assert blocked, "overlapping callbacks did not serialize their progress checks"
    assert emitted == ([] if consent_hold else ["campaign.completed"])



def test_concurrent_provider_holds_keep_first_reason_and_existing_call_state(callback_postgres):
    engine = callback_postgres
    _seed_callbacks(engine, consent_hold=True)
    due = NOW + timedelta(minutes=60)
    with Session(engine) as session:
        pending = session.get(CampaignDispatchJob, "job3")
        pending.status = "claimed"
        pending.eligible_at = due
        pending.claim_token = "worker-owned"
        pending.lease_expires_at = due
        session.add(pending)
        session.commit()

    first_held = Event()
    release_first = Event()
    second_pid: Queue[int] = Queue()

    def hold(*, first):
        with TenantSession(engine, workspace_id="ws") as session:
            campaign = session.get(OutboundCampaign, "campaign")
            assert campaign.status == "running"
            if not first:
                second_pid.put(session.exec(select(func.pg_backend_pid())).one())
            result = campaign_dispatch.pause_campaign(
                session,
                campaign,
                reason="carrier_authentication" if first else "carrier_account_inactive",
                now=NOW if first else NOW + timedelta(seconds=1),
                commit=False,
                running_only=True,
            )
            if first:
                first_held.set()
                assert release_first.wait(10)
            session.commit()
            return result["jobs"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(hold, first=True)
        blocked = False
        try:
            assert first_held.wait(10)
            second = pool.submit(hold, first=False)
            pid = second_pid.get(timeout=10)
            deadline = time.monotonic() + 5
            with engine.connect() as observer:
                while not blocked and time.monotonic() < deadline:
                    blocked = bool(observer.exec_driver_sql(
                        "SELECT pg_blocking_pids(%s)", (pid,),
                    ).scalar_one())
                    if not blocked:
                        time.sleep(0.025)
        finally:
            release_first.set()
        assert blocked, "the two provider holds did not overlap"
        assert first.result(timeout=10) == 1
        assert second.result(timeout=10) == 0

    with Session(engine) as session:
        campaign = session.get(OutboundCampaign, "campaign")
        assert (campaign.status, campaign.pause_reason) == ("paused", "carrier_authentication")
        assert campaign.paused_at == NOW
        pending = session.get(CampaignDispatchJob, "job3")
        assert pending.status == "blocked" and pending.eligible_at == due
        assert pending.claim_token is None and pending.lease_expires_at is None
        assert session.get(CampaignDispatchJob, "job1").status == "accepted"
        assert session.get(CampaignDispatchJob, "job2").status == "accepted"


def test_review_attempt_parent_survives_retention_then_closes(callback_postgres):
    engine = callback_postgres
    _seed_callbacks(engine, consent_hold=False)
    with TenantSession(engine, workspace_id="ws") as session:
        job = session.get(CampaignDispatchJob, "job1")
        job.status = "blocked"
        job.updated_at = NOW
        attempt = session.get(CampaignAttempt, job.attempt_id)
        attempt_id = attempt.id
        attempt.call_id = "call1"
        attempt.status = campaign_dispatch.ACCOUNT_CONFLICT_REVIEW
        call = session.get(Call, "call1")
        call.status = "failed"
        call.carrier_request_state = campaign_dispatch.ACCOUNT_REJECTION_CONFLICT
        call.provider_call_id = "CA" + "1" * 32
        contact = session.get(CampaignContact, attempt.contact_id)
        contact.status = "ambiguous"
        session.add_all([job, attempt, call, contact])
        session.commit()

        aged = NOW + timedelta(days=5)
        counts = campaign_dispatch.cleanup_dispatch_records(
            session, now=aged, record_retention_days=1,
        )
        assert (counts["jobs"], counts["attempts"]) == (0, 0)
        assert session.get(CampaignDispatchJob, "job1") is not None
        result = campaign_dispatch.reconcile_attempt(
            session, session.get(CampaignAttempt, attempt_id), resolution="cancelled", now=aged,
        )
        assert result["status"] == "cancelled"

        counts = campaign_dispatch.cleanup_dispatch_records(
            session, now=aged + timedelta(days=2), record_retention_days=1,
        )
        assert (counts["jobs"], counts["attempts"]) == (1, 1)
        assert session.get(CampaignDispatchJob, "job1") is None
        assert session.get(CampaignAttempt, attempt_id) is None
        assert session.get(Call, "call1") is not None


def test_retention_skips_parent_with_concurrently_locked_attempt(callback_postgres):
    engine = callback_postgres
    _seed_callbacks(engine, consent_hold=False)
    with TenantSession(engine, workspace_id="ws") as session:
        job = session.get(CampaignDispatchJob, "job1")
        job.status = "blocked"
        job.updated_at = NOW
        attempt = session.get(CampaignAttempt, job.attempt_id)
        attempt_id = attempt.id
        attempt.status = "cancelled"
        session.add_all([job, attempt])
        session.commit()
    aged = NOW + timedelta(days=5)

    with TenantSession(engine, workspace_id="ws") as worker:
        worker.get(CampaignAttempt, attempt_id, with_for_update=True)
        with TenantSession(engine, workspace_id="ws") as sweep:
            sweep.connection().exec_driver_sql("SET LOCAL lock_timeout = '600ms'")
            counts = campaign_dispatch.cleanup_dispatch_records(
                sweep, now=aged, record_retention_days=1,
            )
            assert (counts["jobs"], counts["attempts"]) == (0, 0)
            assert sweep.get(CampaignDispatchJob, "job1") is not None
        worker.rollback()

    with TenantSession(engine, workspace_id="ws") as sweep:
        counts = campaign_dispatch.cleanup_dispatch_records(
            sweep, now=aged, record_retention_days=1,
        )
        assert (counts["jobs"], counts["attempts"]) == (1, 1)
        assert sweep.get(Call, "call1") is not None
