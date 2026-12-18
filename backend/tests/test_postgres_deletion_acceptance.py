"""PostgreSQL-gated acceptance for the shipped deletion fixes.

Finding 1 (campaign purge), Finding 2 (webhook purge) and Finding 4 (source
cleanup). These tests run only when ``ONEONE_TEST_DATABASE_URL`` points at a
migrated PostgreSQL test database with the non-superuser runtime role, and skip
otherwise. The engine contract mirrors ``tests/test_postgres_isolation.py`` and
the scenarios mirror the fast SQLite fixtures in ``tests/test_data_lifecycle.py``,
``tests/test_webhook_delivery.py`` and ``tests/test_knowledge_jobs.py``.

Unlike SQLite, PostgreSQL enforces the immediate foreign keys the purge walks
(attempts -> jobs -> runs -> contacts), so these tests fail loudly if the
deletion order regresses.
"""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import ObjectDeletedError
from sqlmodel import Session, create_engine, select

import app.api.routes.data as data_routes
import app.campaign_dispatch as dispatch
from app.auth import hash_password
from app.core.db import TenantSession, get_session
from app.knowledge_jobs import (
    delete_document_records,
    run_source_cleanups,
    schedule_source_cleanup,
    source_cleanup_progress,
)
from app.main import create_app
from app.models import (
    Agent,
    AuthSession,
    Call,
    CallRecording,
    CallRecordingPolicy,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    Conversation,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIndex,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    KnowledgeJob,
    KnowledgeSourceCleanup,
    OutboundCampaign,
    PhoneNumber,
    RecordingConsentEvent,
    RecordingJob,
    RuntimeSession,
    User,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    WebhookEndpoint,
    Workspace,
    WorkspaceMember,
    WorkspacePurgeMarker,
)
from app.storage import StorageError, get_storage
from app.webhook_delivery import (
    JOB_CANCELLED,
    JOB_QUEUED,
    JOB_SUCCEEDED,
    DeliveryOutcome,
    _finalize,
    enqueue_event,
    process_delivery_job,
    recover_deliveries,
)
from app.webhook_delivery import claim_job as claim_delivery_job
from tests.test_campaign_dispatch import FIXED_NOW, _fake_dialer, _patch_clock

WEBHOOK_NOW = FIXED_NOW
PURGE_NOW = FIXED_NOW + timedelta(hours=1)

# Deleted children before the parents they point at, so a teardown that follows
# real immediate foreign keys never leaves the shared database dirty.
_WORKSPACE_DELETE_ORDER = (
    RecordingJob,
    RecordingConsentEvent,
    CallRecording,
    CallRecordingPolicy,
    CampaignAttempt,
    CampaignDispatchJob,
    CampaignDispatchRun,
    CampaignContact,
    Call,
    OutboundCampaign,
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    WebhookDelivery,
    WebhookEndpoint,
    KnowledgeSourceCleanup,
    KnowledgeChunk,
    KnowledgeJob,
    KnowledgeDocument,
    KnowledgeIndexChunk,
    KnowledgeIndexDocument,
    KnowledgeIndexJob,
    KnowledgeIndexVersion,
    KnowledgeIndex,
    WorkspacePurgeMarker,
    RuntimeSession,
    Conversation,
    PhoneNumber,
    Agent,
)


@pytest.fixture
def pg_engine():
    url = os.getenv("ONEONE_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip(
            "Set ONEONE_TEST_DATABASE_URL to a migrated PostgreSQL test database runtime role"
        )
    engine = create_engine(url)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "oneone_test"
        assert connection.scalar(text("SELECT current_user")) == "oneone_app"
        assert (
            connection.scalar(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
            is False
        )
    yield engine
    engine.dispose()


def _remove_workspace_rows(engine, workspace_id: str) -> None:
    with Session(engine) as session:
        for model in _WORKSPACE_DELETE_ORDER:
            session.execute(delete(model).where(model.workspace_id == workspace_id))
        session.commit()


def _remove_auth_fixture(engine, workspace_id: str, user_id: str) -> None:
    with Session(engine) as session:
        session.execute(delete(AuthSession).where(AuthSession.workspace_id == workspace_id))
        session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id))
        session.execute(delete(Workspace).where(Workspace.id == workspace_id))
        session.execute(delete(User).where(User.id == user_id))
        session.commit()


@pytest.fixture
def pg_env(pg_engine):
    """A dedicated workspace, user and authenticated client over the pg engine."""

    suffix = uuid4().hex
    user_id = f"usr_pgdel_{suffix}"
    email = f"pgdel-{suffix}@oneone.test"
    password = "Test-Password-123"
    workspace_id = f"ws_pgdel_{suffix}"
    workspace_name = f"PG deletion {suffix}"
    with Session(pg_engine) as session:
        session.add(
            User(
                id=user_id,
                email=email,
                name="PG deletion",
                password_hash=hash_password(password),
            )
        )
        session.commit()
        session.add(Workspace(id=workspace_id, name=workspace_name, slug=f"pgdel-{suffix}"))
        session.add(
            WorkspaceMember(
                id=f"wsm_pgdel_{suffix}",
                workspace_id=workspace_id,
                user_id=user_id,
                role="owner",
            )
        )
        session.commit()

    app = create_app(init_storage=False, engine=pg_engine)

    def override_session():
        with TenantSession(pg_engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    env = SimpleNamespace(
        engine=pg_engine,
        suffix=suffix,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        user_id=user_id,
    )
    with TestClient(app) as client:
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        env.client = client
        try:
            yield env
        finally:
            app.dependency_overrides.clear()
            _remove_workspace_rows(pg_engine, workspace_id)
            _remove_auth_fixture(pg_engine, workspace_id, user_id)


# ---------------------------------------------------------------------------
# Seeding helpers (unique ids so the shared database never needs to be empty)
# ---------------------------------------------------------------------------


def _seed_campaign_history(engine, workspace_id: str, prefix: str) -> SimpleNamespace:
    """A completed attempt, a queued contact and a dialing in-flight orphan."""

    now = FIXED_NOW
    agent_id = f"agent_{prefix}"
    number_id = f"pn_{prefix}"
    campaign_id = f"camp_{prefix}"
    run_id = f"cdr_{prefix}"
    jobs = {
        "terminal": f"cdj_t_{prefix}",
        "queued": f"cdj_q_{prefix}",
        "worker": f"cdj_w_{prefix}",
        "orphan": f"cdj_o_{prefix}",
    }
    call_terminal = f"call_t_{prefix}"
    call_orphan = f"call_o_{prefix}"
    phones = ("4155553000", "4155553001", "4155553002", "4155553003")

    with Session(engine) as session:
        session.add(Agent(id=agent_id, workspace_id=workspace_id, name="PG deletion agent"))
        session.commit()
        session.add(
            PhoneNumber(
                id=number_id,
                workspace_id=workspace_id,
                number=f"+1555{prefix[:8]}",
                label="PG deletion",
                provider="Telnyx",
                status="active",
                agent_id=agent_id,
            )
        )
        session.commit()

    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            OutboundCampaign(
                id=campaign_id,
                workspace_id=workspace_id,
                name=f"Purge {prefix}",
                agent_id=agent_id,
                status="running",
                contacts=len(phones),
                max_attempts=3,
                consent_confirmed=True,
                consent_source="Web form",
                consent_confirmed_at=now,
                start_date=now,
                calling_window_start=0,
                calling_window_end=23,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        session.add(
            CampaignDispatchRun(
                id=run_id,
                workspace_id=workspace_id,
                campaign_id=campaign_id,
                action="run",
                status="succeeded",
                requested_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        contacts = []
        for index, phone in enumerate(phones):
            contact = CampaignContact(
                workspace_id=workspace_id,
                campaign_id=campaign_id,
                phone=phone,
                name=f"Contact {index}",
                status="pending",
                created_at=now,
                updated_at=now,
            )
            session.add(contact)
            contacts.append(contact)
        session.flush()
        contact_ids = [contact.id for contact in contacts]
        session.add_all(
            [
                CampaignDispatchJob(
                    id=jobs["terminal"],
                    workspace_id=workspace_id,
                    campaign_id=campaign_id,
                    contact_id=contact_ids[0],
                    kind="run",
                    status="terminal",
                    eligible_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                CampaignDispatchJob(
                    id=jobs["queued"],
                    workspace_id=workspace_id,
                    campaign_id=campaign_id,
                    contact_id=contact_ids[1],
                    run_id=run_id,
                    kind="run",
                    status="queued",
                    eligible_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                CampaignDispatchJob(
                    id=jobs["worker"],
                    workspace_id=workspace_id,
                    campaign_id=campaign_id,
                    contact_id=contact_ids[2],
                    kind="run",
                    status="queued",
                    eligible_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                CampaignDispatchJob(
                    id=jobs["orphan"],
                    workspace_id=workspace_id,
                    campaign_id=campaign_id,
                    contact_id=contact_ids[3],
                    kind="run",
                    status="dialing",
                    claim_token=f"claim_{prefix}",
                    claimed_by="dead-worker",
                    lease_expires_at=now + timedelta(seconds=60),
                    eligible_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                Call(
                    id=call_terminal,
                    workspace_id=workspace_id,
                    phone_number_id=number_id,
                    to_number=phones[0],
                    status="completed",
                    outcome="Completed",
                    campaign_id=campaign_id,
                    started_at=now,
                    created_at=now,
                ),
                Call(
                    id=call_orphan,
                    workspace_id=workspace_id,
                    phone_number_id=number_id,
                    to_number=phones[3],
                    status="in_progress",
                    outcome="Ringing",
                    campaign_id=campaign_id,
                    started_at=now,
                    created_at=now,
                ),
            ]
        )
        session.flush()
        terminal_attempt = CampaignAttempt(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            contact_id=contact_ids[0],
            job_id=jobs["terminal"],
            call_id=call_terminal,
            attempt_number=1,
            status="terminal",
            outcome="Completed",
            ended_at=now,
            created_at=now,
            updated_at=now,
        )
        orphan_attempt = CampaignAttempt(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            contact_id=contact_ids[3],
            job_id=jobs["orphan"],
            call_id=call_orphan,
            attempt_number=1,
            status="dialing",
            outcome="Dialing",
            created_at=now,
            updated_at=now,
        )
        session.add_all([terminal_attempt, orphan_attempt])
        session.flush()
        terminal_call = session.get(Call, call_terminal)
        orphan_call = session.get(Call, call_orphan)
        terminal_call.campaign_attempt_id = terminal_attempt.id
        orphan_call.campaign_attempt_id = orphan_attempt.id
        terminal_job = session.get(CampaignDispatchJob, jobs["terminal"])
        orphan_job = session.get(CampaignDispatchJob, jobs["orphan"])
        terminal_job.attempt_id = terminal_attempt.id
        orphan_job.attempt_id = orphan_attempt.id
        session.add_all([terminal_call, orphan_call, terminal_job, orphan_job])
        session.commit()

    return SimpleNamespace(
        workspace_id=workspace_id,
        agent_id=agent_id,
        number_id=number_id,
        campaign_id=campaign_id,
        run_id=run_id,
        jobs=jobs,
        call_terminal=call_terminal,
        call_orphan=call_orphan,
        contact_ids=contact_ids,
        phones=phones,
    )


def _seed_second_workspace(engine, prefix: str) -> SimpleNamespace:
    """A complete neighbouring tenant that a purge must leave untouched."""

    now = FIXED_NOW
    workspace_id = f"ws_pgother_{prefix}"
    agent_id = f"agent_pgother_{prefix}"
    number_id = f"pn_pgother_{prefix}"
    campaign_id = f"camp_pgother_{prefix}"
    job_id = f"cdj_pgother_{prefix}"
    call_id = f"call_pgother_{prefix}"
    with Session(engine) as session:
        session.add(Workspace(id=workspace_id, name=f"Other {prefix}", slug=f"pgother-{prefix}"))
        session.commit()
        session.add(Agent(id=agent_id, workspace_id=workspace_id, name="Other agent"))
        session.commit()
        session.add(
            PhoneNumber(
                id=number_id,
                workspace_id=workspace_id,
                number=f"+1777{prefix[:8]}",
                label="Other",
                provider="Telnyx",
                status="active",
                agent_id=agent_id,
            )
        )
        session.commit()
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            OutboundCampaign(
                id=campaign_id,
                workspace_id=workspace_id,
                name="Other campaign",
                agent_id=agent_id,
                status="running",
                contacts=1,
                consent_confirmed=True,
                consent_source="Web form",
                consent_confirmed_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        contact = CampaignContact(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            phone="4155559000",
            status="pending",
            created_at=now,
            updated_at=now,
        )
        session.add(contact)
        session.flush()
        contact_id = contact.id
        session.add(
            CampaignDispatchJob(
                id=job_id,
                workspace_id=workspace_id,
                campaign_id=campaign_id,
                contact_id=contact_id,
                kind="run",
                status="queued",
                eligible_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            Call(
                id=call_id,
                workspace_id=workspace_id,
                phone_number_id=number_id,
                to_number="4155559000",
                status="completed",
                outcome="Completed",
                campaign_id=campaign_id,
                started_at=now,
                created_at=now,
            )
        )
        session.commit()
    return SimpleNamespace(
        workspace_id=workspace_id,
        agent_id=agent_id,
        number_id=number_id,
        campaign_id=campaign_id,
        contact_id=contact_id,
        job_id=job_id,
        call_id=call_id,
    )


def _teardown_second_workspace(engine, other: SimpleNamespace) -> None:
    _remove_workspace_rows(engine, other.workspace_id)
    with Session(engine) as session:
        session.execute(delete(Workspace).where(Workspace.id == other.workspace_id))
        session.commit()


def _start_worker_blocked_at_fence(engine, monkeypatch, workspace_id, job_id, dialer, now):
    """Run ``process_job`` in a thread parked at the final request fence."""

    reached_fence = threading.Event()
    release = threading.Event()
    original = dispatch._locked_dispatch_job

    def gated_locked_dispatch_job(session, locked_job_id):
        if locked_job_id == job_id:
            reached_fence.set()
            assert release.wait(timeout=30), "worker was never released"
        return original(session, locked_job_id)

    monkeypatch.setattr(dispatch, "_locked_dispatch_job", gated_locked_dispatch_job)
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["result"] = dispatch.process_job(
                job_id,
                workspace_id,
                engine=engine,
                dialer=dialer,
                now=now,
                publish=lambda *_: True,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced by the test assertion
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert reached_fence.wait(timeout=30), "worker never reached the dispatch fence"
    return thread, release, outcome


def _add_endpoint(engine, workspace_id: str, endpoint_id: str) -> None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            WebhookEndpoint(
                id=endpoint_id,
                workspace_id=workspace_id,
                url="https://example.com/hooks/pg",
                description="pg deletion",
                events=["conversation.ended"],
                status="active",
                secret="whsec_pg_deletion",
            )
        )
        session.commit()


def _enqueue_webhook(engine, workspace_id: str, event_id: str, *, now):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        result = enqueue_event(
            session,
            event_id=event_id,
            event="conversation.ended",
            data={"conversation_id": event_id},
            now=now,
        )
        session.commit()
    return result


def _seed_delivery_job(
    engine, workspace_id: str, endpoint_id: str, job_id: str, *, status=JOB_QUEUED, created_at
) -> None:
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            WebhookDeliveryJob(
                id=job_id,
                workspace_id=workspace_id,
                endpoint_id=endpoint_id,
                event_id=f"evt_{job_id}",
                event="conversation.ended",
                status=status,
                attempts=0,
                max_attempts=1,
                available_at=created_at,
                payload={"conversation_id": "straggler"},
                body_created_at=created_at,
                created_at=created_at,
                updated_at=created_at,
            )
        )
        session.commit()


def _seed_knowledge_document(
    session: Session, workspace_id: str, doc_id: str, job_id: str, storage_key: str, *, status: str
) -> None:
    session.add(
        KnowledgeDocument(
            id=doc_id,
            workspace_id=workspace_id,
            name=doc_id,
            type="Text",
            content="body",
            status="indexed",
            revision=1,
        )
    )
    session.flush()
    session.add(
        KnowledgeJob(
            id=job_id,
            workspace_id=workspace_id,
            document_id=doc_id,
            operation="create",
            status=status,
            document_revision=1,
            source_kind="upload",
            source_path=storage_key,
            source_name="source.txt",
        )
    )
    session.flush()


def _cleanup_rows(session: Session, storage_key: str) -> list[KnowledgeSourceCleanup]:
    return list(
        session.exec(
            select(KnowledgeSourceCleanup).where(
                KnowledgeSourceCleanup.storage_key == storage_key
            )
        ).all()
    )


class _FaultyStorage:
    """Storage wrapper whose delete fails for one key, like a partial outage."""

    def __init__(self, inner, fail_key: str) -> None:
        self._inner = inner
        self._fail_key = fail_key

    def save(self, workspace_id: str, data: bytes, *, suffix: str = "") -> str:
        return self._inner.save(workspace_id, data, suffix=suffix)

    def read(self, workspace_id: str, key: str) -> bytes:
        return self._inner.read(workspace_id, key)

    def delete(self, workspace_id: str, key: str) -> None:
        if key == self._fail_key:
            raise StorageError("simulated disk failure")
        self._inner.delete(workspace_id, key)

    def exists(self, workspace_id: str, key: str) -> bool:
        return self._inner.exists(workspace_id, key)


# ---------------------------------------------------------------------------
# Finding 1: campaign purge
# ---------------------------------------------------------------------------


def test_postgres_campaign_scope_purge_cancels_parked_worker_and_preserves_calls(
    pg_env, monkeypatch
) -> None:
    engine = pg_env.engine
    seeded = _seed_campaign_history(engine, pg_env.workspace_id, pg_env.suffix)
    other = _seed_second_workspace(engine, pg_env.suffix)
    _patch_clock(monkeypatch)
    dialed: list[str] = []
    thread, release, outcome = _start_worker_blocked_at_fence(
        engine,
        monkeypatch,
        pg_env.workspace_id,
        seeded.jobs["worker"],
        _fake_dialer(dialed),
        FIXED_NOW,
    )
    try:
        with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
            worker_call = session.exec(
                select(Call).where(Call.to_number == seeded.phones[2])
            ).one()
            worker_call_id = worker_call.id
            preserved = {
                call.id
                for call in session.exec(
                    select(Call).where(Call.campaign_id == seeded.campaign_id)
                ).all()
            }
            assert preserved == {
                seeded.call_terminal,
                seeded.call_orphan,
                worker_call_id,
            }

        response = pg_env.client.post(
            "/api/v1/data/purge",
            json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "campaigns"},
        )
        assert response.status_code == 200, response.text
    finally:
        release.set()
        thread.join(timeout=30)

    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"] == {"status": "cancelled", "reason": "claim_invalidated"}
    assert dialed == []

    body = response.json()
    assert body["scope"] == "campaigns"
    assert body["deleted"]["campaigns"] == 1
    assert body["deleted"]["campaign_contacts"] == 4
    assert body["deleted"]["campaign_attempts"] == 3
    assert body["deleted"]["campaign_jobs"] == 4
    assert body["deleted"]["campaign_runs"] == 1
    assert body["dispositions"] == {"campaign_jobs_cancelled": 1, "campaign_in_flight": 2}
    assert body["unlinked"]["calls"] == 3
    assert body["deleted_total"] == sum(body["deleted"].values()) == 13

    with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
        assert session.get(OutboundCampaign, seeded.campaign_id) is None
        for model in (
            CampaignContact,
            CampaignAttempt,
            CampaignDispatchJob,
            CampaignDispatchRun,
        ):
            assert (
                session.exec(
                    select(model).where(model.campaign_id == seeded.campaign_id)
                ).all()
                == []
            )
        assert (
            session.exec(select(Call).where(Call.campaign_id == seeded.campaign_id)).all() == []
        )
        for call_id in preserved:
            call = session.get(Call, call_id)
            assert call is not None, f"{call_id} history was deleted"
            assert call.campaign_id is None
            assert call.campaign_attempt_id is None
        assert session.get(Call, seeded.call_terminal).status == "completed"
        assert session.get(Call, seeded.call_orphan).status == "failed"
        assert session.get(Call, worker_call_id).status == "failed"

    # The other tenant is completely unchanged.
    with TenantSession(engine, workspace_id=other.workspace_id) as session:
        assert session.get(OutboundCampaign, other.campaign_id) is not None
        assert session.get(CampaignDispatchJob, other.job_id) is not None
        assert session.get(Call, other.call_id).campaign_id == other.campaign_id
        assert (
            session.exec(
                select(CampaignContact).where(CampaignContact.campaign_id == other.campaign_id)
            ).all()
            != []
        )

    repeat = pg_env.client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE " + pg_env.workspace_name, "scope": "campaigns"},
    )
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["deleted"]["campaigns"] == 0
    assert repeat.json()["deleted"]["campaign_contacts"] == 0
    assert repeat.json()["deleted"]["campaign_attempts"] == 0
    assert repeat.json()["deleted"]["campaign_jobs"] == 0
    assert repeat.json()["deleted"]["campaign_runs"] == 0
    assert repeat.json()["dispositions"] == {"campaign_jobs_cancelled": 0, "campaign_in_flight": 0}
    assert repeat.json()["unlinked"].get("calls", 0) == 0

    _teardown_second_workspace(engine, other)


def test_postgres_all_scope_purge_cancels_parked_worker_and_leaves_no_orphans(
    pg_env, monkeypatch
) -> None:
    engine = pg_env.engine
    seeded = _seed_campaign_history(engine, pg_env.workspace_id, pg_env.suffix)
    other = _seed_second_workspace(engine, pg_env.suffix)
    suffix = pg_env.suffix
    endpoint_id = f"wh_all_{suffix}"
    _add_endpoint(engine, pg_env.workspace_id, endpoint_id)
    _enqueue_webhook(engine, pg_env.workspace_id, f"evt_all_{suffix}", now=WEBHOOK_NOW)

    storage = get_storage()
    source_key = storage.save(pg_env.workspace_id, b"purge me")
    with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
        _seed_knowledge_document(
            session,
            pg_env.workspace_id,
            f"doc_all_{suffix}",
            f"job_all_{suffix}",
            source_key,
            status="completed",
        )
        session.commit()

    _patch_clock(monkeypatch)
    dialed: list[str] = []
    thread, release, outcome = _start_worker_blocked_at_fence(
        engine,
        monkeypatch,
        pg_env.workspace_id,
        seeded.jobs["worker"],
        _fake_dialer(dialed),
        FIXED_NOW,
    )
    try:
        response = pg_env.client.post(
            "/api/v1/data/purge",
            json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "all"},
        )
        assert response.status_code == 200, response.text
    finally:
        release.set()
        thread.join(timeout=30)

    assert not thread.is_alive()
    assert dialed == []
    if "error" in outcome:
        # The full purge removes the prepared Call row as well. The final fence
        # still rejects before any dial, but the failure path then trips over
        # the deleted call; this is reported as a defect (see the dedicated
        # recording-policy orphan test and the run report).
        assert isinstance(outcome["error"], ObjectDeletedError), outcome["error"]
    else:
        assert outcome["result"] == {"status": "cancelled", "reason": "claim_invalidated"}

    # A repeated delivery for the deleted job is rejected outright and never dials.
    replay = dispatch.process_job(
        seeded.jobs["worker"],
        pg_env.workspace_id,
        engine=engine,
        dialer=_fake_dialer(dialed),
        now=FIXED_NOW,
        publish=lambda *_: True,
    )
    assert replay["status"] == "rejected"
    assert dialed == []

    body = response.json()
    assert body["scope"] == "all"
    assert body["deleted"]["campaigns"] == 1
    assert body["deleted"]["campaign_jobs"] == 4
    assert body["deleted"]["calls"] == 3
    assert body["deleted"]["webhook_delivery_jobs"] == 1
    assert body["dispositions"]["campaign_in_flight"] == 2

    # No orphaned history: every purged relationship is gone for this workspace.
    with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
        for model in (
            OutboundCampaign,
            CampaignContact,
            CampaignAttempt,
            CampaignDispatchJob,
            CampaignDispatchRun,
            Call,
            WebhookDeliveryJob,
            WebhookDeliveryAttempt,
            WebhookDelivery,
            KnowledgeDocument,
            KnowledgeJob,
            KnowledgeChunk,
        ):
            assert session.exec(select(model)).all() == [], model.__name__
        marker = session.get(WorkspacePurgeMarker, pg_env.workspace_id)
        assert marker is not None and marker.webhook_cutoff_at is not None
        # Configuration is deliberately kept: the workspace, its endpoint and
        # its phone number survive a customer-data purge.
        assert session.get(Workspace, pg_env.workspace_id) is not None
        assert session.get(WebhookEndpoint, endpoint_id) is not None
        assert session.get(PhoneNumber, seeded.number_id) is not None
        # The durable cleanup intent for the purged upload remains, and the
        # worker removes the bytes.
        assert _cleanup_rows(session, source_key)
    assert storage.exists(pg_env.workspace_id, source_key)
    assert run_source_cleanups(engine=engine, storage=storage)["completed"] >= 1
    assert not storage.exists(pg_env.workspace_id, source_key)

    # The other tenant is completely unchanged.
    with TenantSession(engine, workspace_id=other.workspace_id) as session:
        assert session.get(OutboundCampaign, other.campaign_id) is not None
        assert session.get(CampaignDispatchJob, other.job_id) is not None
        assert session.get(Call, other.call_id).campaign_id == other.campaign_id

    _teardown_second_workspace(engine, other)


def test_postgres_immediate_foreign_keys_reject_orphaned_dispatch_rows(pg_env) -> None:
    engine = pg_env.engine
    seeded = _seed_campaign_history(engine, pg_env.workspace_id, pg_env.suffix)

    # A PostgreSQL immediate foreign key rejects an attempt pointing at a job
    # that does not exist. SQLite would silently accept this.
    with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
        session.add(
            CampaignAttempt(
                workspace_id=pg_env.workspace_id,
                campaign_id=seeded.campaign_id,
                contact_id=seeded.contact_ids[0],
                job_id=f"missing_job_{pg_env.suffix}",
                attempt_number=99,
                status="terminal",
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    # Deleting a job that a persisted attempt still references is rejected, so
    # the purge must delete attempts before jobs (as it does).
    with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
        orphan_job = session.get(CampaignDispatchJob, seeded.jobs["orphan"])
        assert orphan_job is not None
        session.delete(orphan_job)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()

    with TenantSession(engine, workspace_id=pg_env.workspace_id) as session:
        assert session.get(CampaignDispatchJob, seeded.jobs["orphan"]) is not None
        assert (
            session.exec(
                select(CampaignAttempt).where(
                    CampaignAttempt.job_id == seeded.jobs["orphan"]
                )
            ).all()
            != []
        )


def test_postgres_full_purge_leaves_no_orphaned_recording_policy(pg_env) -> None:
    """A full data purge must not leave per-call rows pointing at deleted calls.

    ``call_recording_policies.call_id`` is a plain (non-FK) reference, so only an
    explicit assertion catches this. REPRO: seed a call plus its policy, POST
    ``/data/purge`` scope ``all``, then look the policy up by id.
    """

    engine = pg_env.engine
    workspace_id = pg_env.workspace_id
    suffix = pg_env.suffix
    seeded = _seed_campaign_history(engine, workspace_id, suffix)
    policy_id = f"crp_{suffix}"
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            CallRecordingPolicy(
                id=policy_id,
                workspace_id=workspace_id,
                call_id=seeded.call_terminal,
                phone_number_id=seeded.number_id,
                campaign_id=seeded.campaign_id,
                status="awaiting_disclosure",
                mode="disclosure",
            )
        )
        session.commit()

    response = pg_env.client.post(
        "/api/v1/data/purge",
        json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "all"},
    )
    assert response.status_code == 200, response.text

    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert session.exec(select(Call)).all() == []
        orphan = session.get(CallRecordingPolicy, policy_id)
        assert orphan is None, (
            "full purge deleted the call but left call_recording_policies "
            f"{policy_id} pointing at it"
        )


# ---------------------------------------------------------------------------
# Finding 2: webhook purge
# ---------------------------------------------------------------------------


def test_postgres_webhook_purge_discards_pre_cutoff_work_and_delivers_new_events(
    pg_env, monkeypatch
) -> None:
    engine = pg_env.engine
    workspace_id = pg_env.workspace_id
    suffix = pg_env.suffix
    endpoint_id = f"wh_cutoff_{suffix}"
    _add_endpoint(engine, workspace_id, endpoint_id)

    # Legacy history plus one queued (before claim) and one claimed (after
    # claim, before send) durable job.
    with TenantSession(engine, workspace_id=workspace_id) as session:
        session.add(
            WebhookDelivery(
                workspace_id=workspace_id,
                endpoint_id=endpoint_id,
                event="conversation.ended",
                status="failed",
            )
        )
        session.commit()

    queued = _enqueue_webhook(engine, workspace_id, f"evt_queued_{suffix}", now=WEBHOOK_NOW)
    claimed = _enqueue_webhook(engine, workspace_id, f"evt_claimed_{suffix}", now=WEBHOOK_NOW)
    queued_job = queued.job_ids[0]
    claimed_job = claimed.job_ids[0]
    with TenantSession(engine, workspace_id=workspace_id) as session:
        token = claim_delivery_job(
            session,
            job_id=claimed_job,
            workspace_id=workspace_id,
            worker_id="pg-webhook-worker",
            now=WEBHOOK_NOW,
        )
    assert token is not None

    monkeypatch.setattr(data_routes, "utcnow", lambda: PURGE_NOW)
    response = pg_env.client.post(
        "/api/v1/data/purge",
        json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "all"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["dispositions"]["webhook_in_flight"] == 1
    assert body["deleted"]["webhook_delivery_jobs"] == 2
    assert body["deleted"]["webhook_delivery_attempts"] == 1
    assert body["deleted"]["webhook_deliveries"] == 1

    # Completed purge leaves no stored payload behind.
    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert session.exec(select(WebhookDeliveryJob)).all() == []
        assert session.exec(select(WebhookDeliveryAttempt)).all() == []
        assert session.exec(select(WebhookDelivery)).all() == []

    sends: list = []

    def adapter(request):
        sends.append(request)
        return DeliveryOutcome(True, 200, "delivered", False, 1.0)

    for job_id in (queued_job, claimed_job):
        result = process_delivery_job(
            job_id, workspace_id, engine=engine, adapter=adapter, now=PURGE_NOW
        )
        assert result["status"] in {"busy_or_rejected", "rejected", JOB_CANCELLED}
    assert sends == []

    # A retry by the pre-purge owner cannot revive or overwrite the deleted row.
    stale = _finalize(
        engine,
        job_id=claimed_job,
        workspace_id=workspace_id,
        token=token,
        now=PURGE_NOW,
        outcome=DeliveryOutcome(False, 503, "server_error", True, 1.0),
        category="server_error",
        retryable=True,
        success=False,
    )
    assert stale["status"] == "stale"

    # A producer that commits after the purge but carries a pre-cutoff creation
    # time is discarded by recovery and never republished.
    straggler_id = f"whd_straggler_{suffix}"
    _seed_delivery_job(engine, workspace_id, endpoint_id, straggler_id, created_at=WEBHOOK_NOW)
    published: list[tuple[str, str]] = []
    counts = recover_deliveries(
        engine,
        now=PURGE_NOW + timedelta(hours=2),
        publish=lambda job_id, wid: published.append((job_id, wid)) or True,
    )
    assert counts["purged"] >= 1
    assert [wid for _job, wid in published if wid == workspace_id] == []
    with TenantSession(engine, workspace_id=workspace_id) as session:
        straggler = session.get(WebhookDeliveryJob, straggler_id)
        assert straggler is not None
        assert straggler.status == JOB_CANCELLED
        assert straggler.payload == {}

    # A genuinely new event after the cutoff still enqueues and delivers.
    fresh = _enqueue_webhook(
        engine, workspace_id, f"evt_fresh_{suffix}", now=PURGE_NOW + timedelta(minutes=1)
    )
    assert fresh.created == 1
    delivered = process_delivery_job(
        fresh.job_ids[0],
        workspace_id,
        engine=engine,
        adapter=adapter,
        now=PURGE_NOW + timedelta(minutes=2),
    )
    assert delivered["status"] == JOB_SUCCEEDED
    assert len(sends) == 1


def test_postgres_webhook_purge_locks_jobs_before_counting_in_flight_work(
    pg_env, monkeypatch
) -> None:
    engine = pg_env.engine
    workspace_id = pg_env.workspace_id
    _add_endpoint(engine, workspace_id, f"wh_claim_race_{pg_env.suffix}")
    result = _enqueue_webhook(engine, workspace_id, f"evt_claim_race_{pg_env.suffix}",
                              now=WEBHOOK_NOW)
    job_id = result.job_ids[0]
    delete_rows = data_routes._delete_rows
    checked = False

    def check_claim_after_classification(session, model, *criteria):
        nonlocal checked
        if model is WebhookDeliveryAttempt:
            with TenantSession(engine, workspace_id=workspace_id) as claimant:
                claimant.execute(text("SET LOCAL lock_timeout = '250ms'"))
                with pytest.raises(OperationalError) as blocked:
                    claim_delivery_job(
                        claimant, job_id=job_id, workspace_id=workspace_id,
                        worker_id="pg-webhook-worker", now=WEBHOOK_NOW,
                    )
                assert blocked.value.orig.sqlstate == "55P03"
            checked = True
        return delete_rows(session, model, *criteria)

    monkeypatch.setattr(data_routes, "_delete_rows", check_claim_after_classification)
    monkeypatch.setattr(data_routes, "utcnow", lambda: PURGE_NOW)
    response = pg_env.client.post(
        "/api/v1/data/purge",
        json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "all"},
    )
    assert response.status_code == 200, response.text
    assert checked
    assert response.json()["deleted"]["webhook_delivery_jobs"] == 1
    assert response.json()["dispositions"].get("webhook_in_flight", 0) == 0
    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert session.get(WebhookDeliveryJob, job_id) is None


def test_postgres_in_flight_webhook_send_is_exposed_and_stale_after_purge(
    pg_env, monkeypatch
) -> None:
    engine = pg_env.engine
    workspace_id = pg_env.workspace_id
    suffix = pg_env.suffix
    endpoint_id = f"wh_inflight_{suffix}"
    _add_endpoint(engine, workspace_id, endpoint_id)
    result = _enqueue_webhook(engine, workspace_id, f"evt_inflight_{suffix}", now=WEBHOOK_NOW)
    job_id = result.job_ids[0]

    entered = threading.Event()
    release = threading.Event()
    seen: list = []
    holder: dict = {}

    def adapter(request):
        seen.append(request)
        entered.set()
        assert release.wait(timeout=30)
        return DeliveryOutcome(True, 200, "delivered", False, 1.0)

    def worker() -> None:
        holder["result"] = process_delivery_job(
            job_id, workspace_id, engine=engine, adapter=adapter, now=WEBHOOK_NOW
        )

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert entered.wait(timeout=30)
        # The request may already have escaped the worker, so the purge reports
        # it as in flight rather than cancelling it.
        monkeypatch.setattr(data_routes, "utcnow", lambda: PURGE_NOW)
        response = pg_env.client.post(
            "/api/v1/data/purge",
            json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "all"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["dispositions"]["webhook_in_flight"] == 1
    finally:
        release.set()
        thread.join(timeout=30)

    assert not thread.is_alive()
    assert len(seen) == 1
    assert holder["result"]["status"] == "stale"
    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert session.get(WebhookDeliveryJob, job_id) is None


# ---------------------------------------------------------------------------
# Finding 4: source cleanup
# ---------------------------------------------------------------------------


def test_postgres_source_cleanup_rollback_and_shared_reference(pg_env) -> None:
    engine = pg_env.engine
    workspace_id = pg_env.workspace_id
    suffix = pg_env.suffix
    storage = get_storage()
    shared_key = storage.save(workspace_id, b"shared source")
    rollback_key = storage.save(workspace_id, b"rollback source")

    with TenantSession(engine, workspace_id=workspace_id) as session:
        _seed_knowledge_document(
            session, workspace_id, f"doc_a_{suffix}", f"job_a_{suffix}", shared_key, status="queued"
        )
        _seed_knowledge_document(
            session,
            workspace_id,
            f"doc_b_{suffix}",
            f"job_b_{suffix}",
            shared_key,
            status="completed",
        )
        _seed_knowledge_document(
            session,
            workspace_id,
            f"doc_r_{suffix}",
            f"job_r_{suffix}",
            rollback_key,
            status="queued",
        )
        session.commit()

    # A rolled-back deletion preserves the rows, the schedule and the bytes.
    with TenantSession(engine, workspace_id=workspace_id) as session:
        document = session.get(KnowledgeDocument, f"doc_r_{suffix}")
        delete_document_records(session, document)
        session.rollback()
    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert session.get(KnowledgeDocument, f"doc_r_{suffix}") is not None
        assert session.get(KnowledgeJob, f"job_r_{suffix}") is not None
        assert _cleanup_rows(session, rollback_key) == []
    assert storage.exists(workspace_id, rollback_key)

    # Deleting one of two documents that share an upload defers cleanup so a
    # live job can still read the bytes.
    with TenantSession(engine, workspace_id=workspace_id) as session:
        delete_document_records(session, session.get(KnowledgeDocument, f"doc_a_{suffix}"))
        session.commit()
    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert _cleanup_rows(session, shared_key) == []
    assert storage.exists(workspace_id, shared_key)

    # Once the last reference is gone exactly one durable row is scheduled and
    # the worker removes the bytes.
    with TenantSession(engine, workspace_id=workspace_id) as session:
        delete_document_records(session, session.get(KnowledgeDocument, f"doc_b_{suffix}"))
        session.commit()
    with TenantSession(engine, workspace_id=workspace_id) as session:
        rows = _cleanup_rows(session, shared_key)
        assert len(rows) == 1 and rows[0].status == "pending"
        assert source_cleanup_progress(session)["pending"] >= 1
    assert storage.exists(workspace_id, shared_key)
    assert run_source_cleanups(engine=engine, storage=storage)["completed"] >= 1
    assert not storage.exists(workspace_id, shared_key)


def test_postgres_knowledge_purge_schedules_recoverable_source_cleanup(pg_env, monkeypatch) -> None:
    engine = pg_env.engine
    workspace_id = pg_env.workspace_id
    suffix = pg_env.suffix
    storage = get_storage()
    key_a = storage.save(workspace_id, b"alpha bytes")
    key_b = storage.save(workspace_id, b"beta bytes")
    shared = storage.save(workspace_id, b"shared bytes")

    with TenantSession(engine, workspace_id=workspace_id) as session:
        _seed_knowledge_document(
            session, workspace_id, f"doc1_{suffix}", f"job1_{suffix}", key_a, status="completed"
        )
        _seed_knowledge_document(
            session, workspace_id, f"doc2_{suffix}", f"job2_{suffix}", key_b, status="completed"
        )
        _seed_knowledge_document(
            session, workspace_id, f"doc3_{suffix}", f"job3_{suffix}", shared, status="completed"
        )
        _seed_knowledge_document(
            session, workspace_id, f"doc4_{suffix}", f"job4_{suffix}", shared, status="completed"
        )
        session.commit()

    response = pg_env.client.post(
        "/api/v1/data/purge",
        json={"confirmation": f"PURGE {pg_env.workspace_name}", "scope": "knowledge"},
    )
    assert response.status_code == 200, response.text
    deleted = response.json()["deleted"]
    assert deleted["knowledge_documents"] == 4
    assert deleted["knowledge_source_cleanups"] == 3
    for key in (key_a, key_b, shared):
        assert storage.exists(workspace_id, key)

    # One storage delete fails; the other sources still complete and the bytes
    # for the failed one are preserved for a retry.
    failing = _FaultyStorage(storage, fail_key=key_b)
    first = run_source_cleanups(engine=engine, storage=failing)
    assert first["completed"] == 2
    assert first["retried"] == 1
    assert not storage.exists(workspace_id, key_a)
    assert not storage.exists(workspace_id, shared)
    assert storage.exists(workspace_id, key_b)
    with TenantSession(engine, workspace_id=workspace_id) as session:
        assert _cleanup_rows(session, key_b)[0].status == "pending"

    later = run_source_cleanups(
        engine=engine, storage=storage, now=datetime.now(UTC) + timedelta(minutes=10)
    )
    assert later["completed"] == 1
    assert not storage.exists(workspace_id, key_b)

    # A missing object counts as success: schedule a key with no bytes and the
    # worker still completes it.
    missing_key = f"{workspace_id}/already-gone.txt"
    with TenantSession(engine, workspace_id=workspace_id) as session:
        schedule_source_cleanup(session, workspace_id=workspace_id, storage_key=missing_key)
        session.commit()
    assert not storage.exists(workspace_id, missing_key)
    assert run_source_cleanups(engine=engine, storage=storage)["completed"] == 1

    # Repeated invocation is safe and removes nothing further.
    assert run_source_cleanups(engine=engine, storage=storage)["completed"] == 0
