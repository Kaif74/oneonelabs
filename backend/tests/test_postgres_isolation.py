"""Opt-in integration checks against a migrated database using the runtime role."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import aliased
from sqlmodel import Session, create_engine, select

from app.api.routes.webhooks import list_deliveries, read_delivery
from app.core.db import TenantSession
from app.knowledge_jobs import claim_job, process_job
from app.models import (
    Agent,
    AgentTest,
    AgentWorkflow,
    CarrierConnection,
    CarrierNumber,
    Conversation,
    Guardrail,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeJob,
    PhoneNumber,
    ProviderConnection,
    RuntimeSession,
    WebhookDelivery,
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
    WebhookEndpoint,
    Workspace,
    utcnow,
)
from app.models import (
    TestRun as EvaluationRun,
)
from app.publication import AgentPublication, AgentRelease
from app.webhook_delivery import DeliveryOutcome, enqueue_lifecycle, process_delivery_job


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


def test_postgres_runtime_role_scopes_joins_aliases_counts_and_writes(pg_engine):
    suffix = uuid4().hex
    a, b = f"ws_a_{suffix}", f"ws_b_{suffix}"
    aid, bid = f"agent_a_{suffix}", f"agent_b_{suffix}"
    cid = f"conv_{suffix}"
    with Session(pg_engine) as session:
        session.add_all([Workspace(id=a, name="A", slug=a), Workspace(id=b, name="B", slug=b)])
        session.commit()
        session.add_all(
            [Agent(id=aid, workspace_id=a, name="A"), Agent(id=bid, workspace_id=b, name="B")]
        )
        session.commit()
        # An inconsistent legacy row must not expose another tenant through a join.
        session.add(Conversation(id=cid, workspace_id=a, agent_id=bid, agent_name="B"))
        session.commit()
    with Session(pg_engine) as session:
        session.add(
            AgentRelease(
                id=f"rel_{suffix}",
                workspace_id=a,
                agent_id=aid,
                label="Frozen",
                digest="0" * 64,
                snapshot={},
                created_by="test",
            )
        )
        session.commit()
    try:
        with pg_engine.connect() as connection:
            with pytest.raises(DBAPIError, match="immutable"):
                connection.execute(
                    text("UPDATE agent_releases SET label = 'changed' WHERE id = :id"),
                    {"id": f"rel_{suffix}"},
                )
            connection.rollback()
        with TenantSession(pg_engine, workspace_id=a) as session:
            assert session.get(Agent, bid) is None
            rows = session.exec(select(Agent).where(Agent.id.in_([aid, bid]))).all()
            assert [row.id for row in rows] == [aid]
            joined = session.exec(
                select(Conversation, Agent)
                .join(Agent, Conversation.agent_id == Agent.id)
                .where(Conversation.id == cid)
            ).all()
            assert joined == []
            other = aliased(Agent)
            assert session.exec(select(other).where(other.id == bid)).all() == []
            changed = session.execute(update(Agent).where(Agent.id == bid).values(name="stolen"))
            assert changed.rowcount == 0
            session.commit()
            session.add(Agent(id=f"bad_{suffix}", workspace_id=b, name="forbidden"))
            with pytest.raises(RuntimeError, match="Cross-workspace insert"):
                session.flush()
            session.rollback()
        with Session(pg_engine) as session:
            assert session.get(Agent, bid).name == "B"
        with pg_engine.begin() as connection:
            with pytest.raises(DBAPIError):
                connection.execute(text("CREATE TABLE forbidden_schema_change (id integer)"))
    finally:
        with Session(pg_engine) as session:
            session.delete(session.get(AgentRelease, f"rel_{suffix}"))
            session.delete(session.get(Conversation, cid))
            session.delete(session.get(Agent, aid))
            session.delete(session.get(Agent, bid))
            session.commit()
            session.delete(session.get(Workspace, a))
            session.delete(session.get(Workspace, b))
            session.commit()


def test_postgres_webhook_lifecycle_history_under_runtime_role(pg_engine, monkeypatch):
    suffix = uuid4().hex
    owner, other, endpoint = f"ws_hook_{suffix}", f"ws_other_{suffix}", f"wh_{suffix}"
    wakeups = []
    monkeypatch.setattr(
        "app.webhook_delivery._default_publish",
        lambda job_id, workspace_id: not wakeups.append((job_id, workspace_id)),
    )
    with Session(pg_engine) as session:
        session.add_all([Workspace(id=id_, name=id_, slug=id_) for id_ in (owner, other)])
        session.commit()
        session.add(
            WebhookEndpoint(
                id=endpoint,
                workspace_id=owner,
                url="https://example.com/receiver",
                events=["conversation.ended"],
                secret="synthetic-secret",
            )
        )
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=owner) as session:
            session.add(WebhookDelivery(endpoint_id=endpoint, event="conversation.ended"))
            enqueue_lifecycle(session, "conversation.ended", "conv_test", {"outcome": "Resolved"})
            assert not wakeups
            session.commit()
            assert len(wakeups) == 1
        job_id, workspace_id = wakeups[0]
        result = process_delivery_job(
            job_id, workspace_id, engine=pg_engine,
            adapter=lambda _request: DeliveryOutcome(True, 200, "delivered", False, 3),
        )
        assert result["status"] == "succeeded"
        with TenantSession(pg_engine, workspace_id=owner) as session:
            history = list_deliveries(endpoint, session, limit=1, offset=0)
            assert history.total == 2
            assert history.items[0].id == job_id and history.items[0].latency_ms == 3
            older = list_deliveries(endpoint, session, limit=1, offset=1)
            assert isinstance(older.items[0].id, int)
        with TenantSession(pg_engine, workspace_id=other) as session:
            assert session.get(WebhookDeliveryJob, job_id) is None
            with pytest.raises(HTTPException) as denied:
                read_delivery(endpoint, job_id, session)
            assert denied.value.status_code == 404
    finally:
        with Session(pg_engine) as session:
            for model in (WebhookDeliveryAttempt, WebhookDeliveryJob, WebhookDelivery):
                session.execute(delete(model).where(model.workspace_id == owner))
            session.execute(delete(WebhookEndpoint).where(WebhookEndpoint.id == endpoint))
            session.execute(delete(Workspace).where(Workspace.id.in_((owner, other))))
            session.commit()


def test_postgres_workflow_schema_version_persists_under_runtime_role(pg_engine):
    suffix = uuid4().hex
    workspace_id, other_workspace = f"ws_wf_{suffix}", f"ws_wf_other_{suffix}"
    agent_id, workflow_id = f"agent_wf_{suffix}", f"wf_{suffix}"
    with Session(pg_engine) as session:
        session.add_all(
            [
                Workspace(id=workspace_id, name="Workflow", slug=workspace_id),
                Workspace(id=other_workspace, name="Other", slug=other_workspace),
            ]
        )
        session.commit()
        session.add(Agent(id=agent_id, workspace_id=workspace_id, name="Workflow"))
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            session.add(
                AgentWorkflow(
                    id=workflow_id,
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    schema_version=2,
                    nodes=[
                        {"id": "start", "kind": "trigger", "title": "Start", "config": {}},
                        {
                            "id": "collect",
                            "kind": "agent",
                            "title": "Collect",
                            "config": {
                                "completion": {
                                    "type": "caller_text",
                                    "operator": "contains",
                                    "value": "Friday",
                                }
                            },
                        },
                    ],
                    edges=[{"id": "e1", "from": "start", "to": "collect"}],
                    updated_by="test",
                )
            )
            session.commit()
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            stored = session.get(AgentWorkflow, workflow_id)
            assert stored.schema_version == 2
            assert stored.nodes[1]["config"]["completion"]["value"] == "Friday"
            stored.schema_version = 2
            stored.edges = [{"id": "e2", "from": "start", "to": "collect", "priority": 1}]
            session.add(stored)
            session.commit()
        with TenantSession(pg_engine, workspace_id=other_workspace) as session:
            assert session.get(AgentWorkflow, workflow_id) is None
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            assert session.get(AgentWorkflow, workflow_id).edges[0]["priority"] == 1
    finally:
        with Session(pg_engine) as session:
            workflow = session.get(AgentWorkflow, workflow_id)
            if workflow is not None:
                session.delete(workflow)
                session.commit()
            session.delete(session.get(Agent, agent_id))
            session.commit()
            session.delete(session.get(Workspace, workspace_id))
            session.delete(session.get(Workspace, other_workspace))
            session.commit()


def test_postgres_knowledge_jobs_are_workspace_scoped_and_claimed_once(pg_engine):
    suffix = uuid4().hex
    a, b = f"ws_job_a_{suffix}", f"ws_job_b_{suffix}"
    doc_a = f"doc_job_a_{suffix}"
    job_a = f"job_job_a_{suffix}"
    with Session(pg_engine) as session:
        session.add_all([Workspace(id=a, name="A", slug=a), Workspace(id=b, name="B", slug=b)])
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=a) as session:
            session.add(
                KnowledgeDocument(
                    id=doc_a,
                    name="Scoped",
                    content="Scoped content",
                    status="processing",
                    revision=1,
                )
            )
            session.flush()
            session.add(
                KnowledgeJob(
                    id=job_a,
                    document_id=doc_a,
                    operation="create",
                    status="queued",
                    document_revision=1,
                    source_kind="document",
                )
            )
            session.commit()

        now = utcnow()

        def claim(worker):
            with TenantSession(pg_engine, workspace_id=a) as session:
                return claim_job(session, job_id=job_a, workspace_id=a, worker_id=worker, now=now)

        with ThreadPoolExecutor(max_workers=4) as workers:
            tokens = list(workers.map(claim, ["worker-a", "worker-b", "worker-c", "worker-d"]))
        assert sum(token is not None for token in tokens) == 1

        # The same lock used by API edits refreshes ORM state after a competing edit.
        from app.api.routes.knowledge import get_document_or_404

        def edit(_):
            with TenantSession(pg_engine, workspace_id=a) as session:
                session.get(KnowledgeDocument, doc_a)  # Potentially stale identity map.
                document = get_document_or_404(session, doc_a, lock=True)
                document.revision += 1
                revision = document.revision
                session.add(document)
                session.commit()
                return revision

        with ThreadPoolExecutor(max_workers=4) as workers:
            revisions = list(workers.map(edit, range(4)))
        assert sorted(revisions) == [2, 3, 4, 5]
        with TenantSession(pg_engine, workspace_id=b) as session:
            assert session.get(KnowledgeJob, job_a) is None
            assert session.get(KnowledgeDocument, doc_a) is None
        with TenantSession(pg_engine, workspace_id=a) as session:
            assert (
                claim_job(
                    session,
                    job_id=job_a,
                    workspace_id=a,
                    worker_id="worker-b",
                    now=now,
                )
                is None
            )
        rejected = process_job(job_a, b, engine=pg_engine)
        assert rejected["status"] == "rejected"
    finally:
        with Session(pg_engine) as session:
            for model in (KnowledgeJob, KnowledgeChunk, KnowledgeDocument):
                for row in session.exec(select(model).where(model.workspace_id.in_([a, b]))):
                    session.delete(row)
                session.commit()
            session.delete(session.get(Workspace, a))
            session.delete(session.get(Workspace, b))
            session.commit()


def test_postgres_evaluation_persists_shared_runtime_and_json_evidence(pg_engine):
    from app.evals import evaluate_test

    suffix = uuid4().hex
    workspace_id, agent_id = f"ws_{suffix}", f"agent_{suffix}"
    test_id, guardrail_id = f"test_{suffix}", f"guard_{suffix}"
    with Session(pg_engine) as session:
        session.add(Workspace(id=workspace_id, name="Evaluation", slug=workspace_id))
        session.commit()
        session.add(Agent(id=agent_id, workspace_id=workspace_id, name="Evaluation"))
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            test = AgentTest(id=test_id, agent_id=agent_id, name="Blocked input", scenario=["pool"])
            session.add(test)
            session.add(
                Guardrail(
                    id=guardrail_id,
                    agent_id=agent_id,
                    name="No provider required",
                    config={"phrases": ["pool"]},
                )
            )
            session.commit()
            run = evaluate_test(session, test, session.get(Agent, agent_id))
            session.expire_all()
            persisted = session.get(EvaluationRun, run.id)
            assert persisted.status == "passed", persisted.error
            assert persisted.tool_mode == "stubbed"
            assert persisted.test_snapshot["scenario"] == ["pool"]
            assert persisted.turn_events[0]["guardrails"]
            assert len(persisted.configuration_digest) == 64
            runtime = session.get(RuntimeSession, persisted.runtime_session_id)
            assert runtime.status == "ended"
            assert runtime.agent_id == agent_id
            assert runtime.execution_snapshot["agent"]["name"] == "Evaluation"
    finally:
        with Session(pg_engine) as session:
            for model in (EvaluationRun, RuntimeSession, Conversation, Guardrail, AgentTest):
                for row in session.exec(select(model).where(model.workspace_id == workspace_id)):
                    session.delete(row)
                session.commit()
            session.delete(session.get(Agent, agent_id))
            session.commit()
            session.delete(session.get(Workspace, workspace_id))
            session.commit()


def test_postgres_voice_generation_fences_stale_writes(pg_engine):
    from app.runtime import _finalize_turn
    from app.voice_ownership import VoiceOwnershipLost
    from app.voice_worker import OwnershipGuard

    suffix = uuid4().hex
    workspace_id, agent_id = f"ws_{suffix}", f"agent_{suffix}"
    conversation_id, runtime_id = f"conv_{suffix}", f"rt_{suffix}"
    with Session(pg_engine) as session:
        session.add(Workspace(id=workspace_id, name="Voice fence", slug=workspace_id))
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            session.add(Agent(id=agent_id, name="Voice fence"))
            session.commit()
            session.add(
                Conversation(id=conversation_id, agent_id=agent_id, agent_name="Voice fence")
            )
            session.commit()
            session.add(
                RuntimeSession(
                    id=runtime_id,
                    agent_id=agent_id,
                    conversation_id=conversation_id,
                    voice_worker_id="new-worker",
                    voice_generation=2,
                )
            )
            session.commit()
            runtime = session.get(RuntimeSession, runtime_id)
            session.info["voice_fence"] = OwnershipGuard(9999999999, runtime_id, "old-worker", 1)
            with pytest.raises(VoiceOwnershipLost):
                _finalize_turn(
                    session,
                    runtime,
                    session.get(Conversation, conversation_id),
                    [{"role": "agent", "text": "stale"}],
                    utcnow(),
                    terminal=False,
                )
            session.rollback()
            assert session.get(RuntimeSession, runtime_id).turn_count == 0
            assert session.get(Conversation, conversation_id).transcript == []
    finally:
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            for model in (RuntimeSession, Conversation, Agent):
                for row in session.exec(select(model)).all():
                    session.delete(row)
                session.commit()
        with Session(pg_engine) as session:
            session.delete(session.get(Workspace, workspace_id))
            session.commit()


def test_postgres_carrier_tables_are_workspace_scoped(pg_engine):
    suffix = uuid4().hex
    a, b = f"ws_carrier_a_{suffix}", f"ws_carrier_b_{suffix}"
    conn_a, conn_b = f"conn_a_{suffix}", f"conn_b_{suffix}"
    num_a, num_b = f"num_a_{suffix}", f"num_b_{suffix}"
    phone_a, phone_b = f"phone_a_{suffix}", f"phone_b_{suffix}"

    # Plain sessions model trusted bootstrap/migration work: both tenants are
    # provisioned directly, so the restricted-role scoping is what is under test.
    with Session(pg_engine) as session:
        session.add_all([Workspace(id=a, name="A", slug=a), Workspace(id=b, name="B", slug=b)])
        session.commit()
        session.add_all(
            [
                PhoneNumber(id=phone_a, workspace_id=a, number=f"+1555{suffix[:8]}", label="A"),
                PhoneNumber(id=phone_b, workspace_id=b, number=f"+1556{suffix[:8]}", label="B"),
            ]
        )
        session.commit()
        session.add_all(
            [
                CarrierConnection(
                    id=conn_a,
                    workspace_id=a,
                    name="A carrier",
                    account_ref=f"AC_a_{suffix}",
                ),
                CarrierConnection(
                    id=conn_b,
                    workspace_id=b,
                    name="B carrier",
                    account_ref=f"AC_b_{suffix}",
                ),
            ]
        )
        session.commit()
        session.add_all(
            [
                CarrierNumber(
                    id=num_a,
                    workspace_id=a,
                    carrier_connection_id=conn_a,
                    phone_number_id=phone_a,
                    account_sid=f"AC_a_{suffix}",
                    number_sid=f"PN_a_{suffix}",
                    normalized_number=f"+1555{suffix[:8]}",
                ),
                CarrierNumber(
                    id=num_b,
                    workspace_id=b,
                    carrier_connection_id=conn_b,
                    phone_number_id=phone_b,
                    account_sid=f"AC_b_{suffix}",
                    number_sid=f"PN_b_{suffix}",
                    normalized_number=f"+1556{suffix[:8]}",
                ),
            ]
        )
        session.commit()

    try:
        with TenantSession(pg_engine, workspace_id=a) as session:
            # Reads of the other tenant are invisible, by identity and by query.
            assert session.get(CarrierConnection, conn_b) is None
            assert session.get(CarrierNumber, num_b) is None
            assert [
                row.id
                for row in session.exec(
                    select(CarrierConnection).where(
                        CarrierConnection.id.in_([conn_a, conn_b])
                    )
                )
            ] == [conn_a]
            assert [
                row.id
                for row in session.exec(
                    select(CarrierNumber).where(CarrierNumber.id.in_([num_a, num_b]))
                )
            ] == [num_a]

            # A cross-workspace UPDATE/DELETE statement is scoped away entirely.
            changed = session.execute(
                update(CarrierConnection)
                .where(CarrierConnection.id == conn_b)
                .values(name="stolen")
            )
            assert changed.rowcount == 0
            removed = session.execute(
                delete(CarrierNumber).where(CarrierNumber.id == num_b)
            )
            assert removed.rowcount == 0

            # Reassigning our own row's workspace is rejected before it reaches SQL.
            stolen = session.get(CarrierConnection, conn_a)
            stolen.workspace_id = b
            with pytest.raises(RuntimeError, match="Workspace reassignment rejected"):
                session.flush()
            session.rollback()

        # Neither the update nor the delete escaped its tenant.
        with Session(pg_engine) as session:
            assert session.get(CarrierConnection, conn_b).name == "B carrier"
            assert session.get(CarrierNumber, num_b) is not None
    finally:
        with Session(pg_engine) as session:
            for row in session.exec(
                select(CarrierNumber).where(CarrierNumber.workspace_id.in_([a, b]))
            ):
                session.delete(row)
            session.commit()
            for row in session.exec(
                select(CarrierConnection).where(CarrierConnection.workspace_id.in_([a, b]))
            ):
                session.delete(row)
            session.commit()
            for row in session.exec(
                select(PhoneNumber).where(PhoneNumber.workspace_id.in_([a, b]))
            ):
                session.delete(row)
            session.commit()
            session.delete(session.get(Workspace, a))
            session.delete(session.get(Workspace, b))
            session.commit()


def test_postgres_route_guards_hold_eligibility_locks_through_update(pg_engine):
    from app.installation_wizard import route_readiness_guards

    suffix = uuid4().hex
    workspace_id = f"ws_route_{suffix}"
    agent_id = f"agent_{suffix}"
    provider_id = f"pc_{suffix}"
    number_id = f"pn_{suffix}"
    carrier_id = f"cc_{suffix}"
    registration_id = f"cn_{suffix}"
    registration = CarrierNumber(
        id=registration_id,
        workspace_id=workspace_id,
        carrier_connection_id=carrier_id,
        phone_number_id=number_id,
        account_sid=f"AC{suffix}",
        number_sid=f"PN{suffix}",
        normalized_number="4155550187",
    )
    release = AgentRelease(
        id=f"rel_{suffix}",
        workspace_id=workspace_id,
        agent_id=agent_id,
        digest="0" * 64,
        created_by="test",
        snapshot={"providers": {"speech": {"id": provider_id}}},
    )

    with Session(pg_engine) as seed:
        seed.add(Workspace(id=workspace_id, name="Route test", slug=workspace_id))
        seed.flush()
        seed.add(Agent(id=agent_id, workspace_id=workspace_id, name="Destination"))
        seed.flush()
        seed.add(
            AgentPublication(agent_id=agent_id, workspace_id=workspace_id, release_id=release.id)
        )
        seed.add(
            ProviderConnection(
                id=provider_id,
                workspace_id=workspace_id,
                name="Speech",
                kind="speech",
                endpoint="https://api.deepgram.com",
                model="nova-3",
                status="connected",
                credentials_encrypted="old-test-value",
            )
        )
        seed.add(
            PhoneNumber(
                id=number_id, workspace_id=workspace_id, number="+14155550187", label="Route test"
            )
        )
        seed.add(
            CarrierConnection(
                id=carrier_id,
                workspace_id=workspace_id,
                name="Twilio",
                account_ref=registration.account_sid,
                credentials_encrypted="carrier-test-value",
                status="connected",
            )
        )
        seed.flush()
        seed.add(registration)
        seed.commit()
        seed.refresh(registration)

    assign_number = (
        update(PhoneNumber)
        .where(PhoneNumber.id == number_id, *route_readiness_guards(release, registration))
        .values(agent_id=agent_id)
    )
    rotate_provider = (
        update(ProviderConnection)
        .where(ProviderConnection.id == provider_id)
        .values(credentials_encrypted="new-test-value", status="untested")
    )
    try:
        with (
            TenantSession(pg_engine, workspace_id=workspace_id) as routing,
            TenantSession(pg_engine, workspace_id=workspace_id) as rotation,
        ):
            pause_agent = update(Agent).where(Agent.id == agent_id).values(status="paused")
            assert rotation.execute(pause_agent).rowcount == 1
            with pytest.raises(DBAPIError) as concurrent_edit:
                routing.execute(assign_number)
            assert concurrent_edit.value.orig.sqlstate == "55P03"
            routing.rollback()
            rotation.rollback()

            assert routing.execute(assign_number).rowcount == 1
            for invalidate in (
                rotate_provider,
                pause_agent,
                update(CarrierConnection)
                .where(CarrierConnection.id == carrier_id)
                .values(status="revoked"),
                update(CarrierNumber)
                .where(CarrierNumber.id == registration_id)
                .values(status="revoked"),
                update(PhoneNumber).where(PhoneNumber.id == number_id).values(provider="Telnyx"),
            ):
                rotation.execute(text("SET LOCAL lock_timeout = '250ms'"))
                with pytest.raises(DBAPIError) as blocked:
                    rotation.execute(invalidate)
                assert blocked.value.orig.sqlstate == "55P03"
                rotation.rollback()

            routing.commit()
            assert rotation.execute(rotate_provider).rowcount == 1
            rotation.commit()
            assert routing.execute(assign_number).rowcount == 0
    finally:
        with TenantSession(pg_engine, workspace_id=workspace_id) as cleanup:
            for model in (
                CarrierNumber,
                PhoneNumber,
                CarrierConnection,
                AgentPublication,
                ProviderConnection,
                Agent,
            ):
                cleanup.execute(delete(model).where(model.workspace_id == workspace_id))
            cleanup.execute(delete(Workspace).where(Workspace.id == workspace_id))
            cleanup.commit()


def test_postgres_runtime_role_persists_license_admission_fields(pg_engine):
    """The runtime role can persist and read admission identity under its workspace."""

    suffix = uuid4().hex
    ws = f"ws_adm_{suffix}"
    other = f"ws_adm_other_{suffix}"
    agent = f"agent_adm_{suffix}"
    conv = f"conv_adm_{suffix}"
    runtime_id = f"rt_adm_{suffix}"
    with Session(pg_engine) as session:
        session.add_all(
            [
                Workspace(id=ws, name="Admission", slug=ws),
                Workspace(id=other, name="Other", slug=other),
            ]
        )
        session.commit()
        session.add(Agent(id=agent, workspace_id=ws, name="Admission agent"))
        session.commit()
        session.add(Conversation(id=conv, workspace_id=ws, agent_id=agent, agent_name="Admission"))
        session.commit()
    try:
        with TenantSession(pg_engine, workspace_id=ws) as session:
            session.add(
                RuntimeSession(
                    id=runtime_id,
                    workspace_id=ws,
                    agent_id=agent,
                    conversation_id=conv,
                    status="active",
                    admission_entitlement_id="ent_pg_admission",
                    admission_checked_at=utcnow(),
                )
            )
            session.commit()
        with pg_engine.connect() as connection:
            stored = connection.execute(
                text(
                    "SELECT admission_entitlement_id, admission_checked_at "
                    "FROM runtime_sessions WHERE id = :id"
                ),
                {"id": runtime_id},
            ).one()
            assert stored[0] == "ent_pg_admission"
            assert stored[1] is not None
        # Another tenant's scoped session cannot read the admitted session row.
        with TenantSession(pg_engine, workspace_id=other) as session:
            assert session.get(RuntimeSession, runtime_id) is None
        # The runtime role may not reassign the workspace of an admitted session.
        with TenantSession(pg_engine, workspace_id=ws) as session:
            runtime = session.get(RuntimeSession, runtime_id)
            runtime.workspace_id = other
            with pytest.raises(RuntimeError, match="reassignment rejected"):
                session.flush()
            session.rollback()
    finally:
        with Session(pg_engine) as session:
            session.delete(session.get(RuntimeSession, runtime_id))
            session.commit()
            session.delete(session.get(Conversation, conv))
            session.delete(session.get(Agent, agent))
            session.commit()
            session.delete(session.get(Workspace, ws))
            session.delete(session.get(Workspace, other))
            session.commit()


def test_postgres_campaign_unsent_failure_preserves_foreign_keys(pg_engine, monkeypatch):
    from app.campaign_dispatch import enqueue_run, process_job
    from app.carrier import CarrierUnavailableError
    from app.models import (
        Call,
        CallRecording,
        CallRecordingPolicy,
        CampaignAttempt,
        CampaignContact,
        CampaignDispatchJob,
        CampaignDispatchRun,
        OutboundCampaign,
        RecordingConsentEvent,
        RecordingJob,
    )
    from tests.test_campaign_dispatch import FIXED_NOW, _patch_clock, _seed_campaign

    _patch_clock(monkeypatch)
    suffix = uuid4().hex
    workspace_id = "ws_dispatch_" + suffix
    agent_id = "agent_dispatch_" + suffix
    number_id = "pn_dispatch_" + suffix
    campaign_id = "camp_dispatch_" + suffix
    with Session(pg_engine) as session:
        session.add(Workspace(id=workspace_id, name="Dispatch review", slug=workspace_id))
        session.commit()
        session.add(Agent(id=agent_id, workspace_id=workspace_id, name="Review agent"))
        session.commit()
        session.add(
            PhoneNumber(
                id=number_id,
                workspace_id=workspace_id,
                number="+14155550199",
                label="Dispatch review",
                provider="Telnyx",
                status="active",
                agent_id=agent_id,
            )
        )
        session.commit()
    try:
        (contact_id,) = _seed_campaign(
            pg_engine, workspace_id=workspace_id, campaign_id=campaign_id, agent_id=agent_id
        )
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            run = enqueue_run(
                session,
                session.get(OutboundCampaign, campaign_id),
                limit=1,
                now=FIXED_NOW,
                publish=lambda *_: True,
            )

        def unavailable(prepared):
            raise CarrierUnavailableError("Unavailable before send")

        result = process_job(
            run.job_ids[0],
            workspace_id,
            engine=pg_engine,
            now=FIXED_NOW,
            dialer=unavailable,
            publish=lambda *_: True,
        )
        assert result["status"] == "blocked"
        with TenantSession(pg_engine, workspace_id=workspace_id) as session:
            attempt = session.exec(select(CampaignAttempt)).one()
            assert session.get(Call, attempt.call_id).status == "failed"
            assert session.get(CampaignContact, contact_id).attempts == 0
    finally:
        with Session(pg_engine) as session:
            for model in (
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
                PhoneNumber,
                Agent,
                Workspace,
            ):
                session.execute(
                    delete(model).where(
                        model.id == workspace_id
                        if model is Workspace
                        else model.workspace_id == workspace_id
                    )
                )
            session.commit()
