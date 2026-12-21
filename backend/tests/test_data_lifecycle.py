import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlmodel import select

from app.api.routes import data as data_routes
from app.core.db import TenantSession
from app.models import (
    Agent,
    Call,
    CallRecordingPolicy,
    CampaignAttempt,
    CampaignContact,
    CampaignDispatchJob,
    CampaignDispatchRun,
    Conversation,
    OutboundCampaign,
    RecordingConsentEvent,
    User,
    Workspace,
    WorkspacePurgeMarker,
)

DEMO_WORKSPACE_ID = "ws_demo"
ACME_WORKSPACE_ID = "ws_acme"
TEST_PASSWORD = "Test-Password-123"


def login(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD}
    )
    assert response.status_code == 200, response.text


def test_export_returns_tenant_archive_without_secrets(client: TestClient) -> None:
    response = client.get("/api/v1/data/export")
    assert response.status_code == 200, response.text
    assert "attachment" in response.headers["content-disposition"]

    body = response.json()
    assert body["schema_version"] == "1.0"
    assert body["generated_at"]
    assert body["workspace_id"] == DEMO_WORKSPACE_ID
    assert body["workspace"]["name"] == "Inni's workspace"
    assert body["workspace"]["retention_days"] >= 1

    for key in (
        "agents",
        "conversations",
        "end_users",
        "campaigns",
        "campaign_contacts",
        "calls",
        "knowledge_documents",
        "channels",
        "integrations",
        "guardrails",
        "procedures",
        "workflow",
        "tools",
        "tests",
        "versions",
        "issues",
        "phone_numbers",
        "webhook_endpoints",
    ):
        assert key in body
        assert isinstance(body[key], list)

    assert body["agents"]
    assert body["conversations"]
    assert body["conversations"][0]["transcript"]
    assert body["counts"]["agents"] == len(body["agents"])
    assert body["counts"]["conversations"] == len(body["conversations"])

    for tool in body["tools"]:
        assert "auth_secret" not in tool
        assert "headers" in tool
    for endpoint in body["webhook_endpoints"]:
        assert "secret" not in endpoint
        assert "has_secret" in endpoint
    for integration in body["integrations"]:
        assert "credentials_encrypted" not in integration
    for number in body["phone_numbers"]:
        assert "sip_secret" not in number
        assert "has_sip_secret" in number
    for document in body["knowledge_documents"]:
        assert "content" not in document


def test_export_is_scoped_to_the_current_workspace(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(
            Agent(
                id="agent_acme",
                workspace_id=ACME_WORKSPACE_ID,
                name="Acme Only Agent",
            )
        )
        session.add(
            Conversation(
                id="conv_acme",
                workspace_id=ACME_WORKSPACE_ID,
                agent_id="agent_acme",
                agent_name="Acme Only Agent",
                user_name="Acme Customer",
                transcript=[
                    {"id": "t1", "role": "user", "text": "Acme secret transcript"}
                ],
            )
        )
        session.commit()

    demo_export = client.get("/api/v1/data/export").json()
    assert "conv_acme" not in {item["id"] for item in demo_export["conversations"]}
    assert "agent_acme" not in {item["id"] for item in demo_export["agents"]}
    assert all(
        conversation["workspace_id"] == DEMO_WORKSPACE_ID
        for conversation in demo_export["conversations"]
    )

    switched = client.post(
        "/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID}
    )
    assert switched.status_code == 200, switched.text

    acme_export = client.get("/api/v1/data/export").json()
    assert acme_export["workspace_id"] == ACME_WORKSPACE_ID
    assert "conv_acme" in {item["id"] for item in acme_export["conversations"]}
    assert "agent_acme" in {item["id"] for item in acme_export["agents"]}
    assert all(
        conversation["workspace_id"] == ACME_WORKSPACE_ID
        for conversation in acme_export["conversations"]
    )


@pytest.fixture()
def purge_spy(monkeypatch):
    """Prove routing/validation without running a deletion or cleaning up media."""
    calls = []

    def spy(scope):
        def invoke(session):
            calls.append((scope, session.workspace_id))
            return {}, {}

        return invoke

    for scope in ("conversations", "end_users", "campaigns", "knowledge", "all"):
        monkeypatch.setattr(data_routes, f"_purge_{scope}", spy(scope))
    monkeypatch.setattr(data_routes, "touch_index", lambda *_, **__: None)
    return calls


def test_purge_requires_exact_server_phrase_before_side_effects(
    client: TestClient, engine: Engine, purge_spy,
) -> None:
    endpoint = "/api/v1/data/purge"
    config = client.get("/api/v1/data/retention").json()
    phrase = config["purge_confirmation_phrase"]
    assert phrase == "PURGE Inni's workspace"

    for invalid in (
        config["workspace_name"], "PURGE", phrase.lower(),
        f" {phrase}", f"{phrase} ", "PURGE Acme", "PURGE Inni's  workspace",
    ):
        rejected = client.post(
            endpoint, json={"confirmation": invalid, "scope": "conversations"},
        )
        assert rejected.status_code == 400, (invalid, rejected.text)
        assert phrase in rejected.json()["detail"]

    unknown = client.post(endpoint, json={"confirmation": phrase, "scope": "everything"})
    assert unknown.status_code == 400
    assert "Unknown purge scope" in unknown.json()["detail"]
    assert purge_spy == []

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        before = len(session.exec(select(Conversation)).all())
    assert before > 0
    valid = client.post(
        endpoint,
        json={"confirmation": phrase, "scope": "conversations", "workspace_id": DEMO_WORKSPACE_ID},
    )
    assert valid.status_code == 200, valid.text
    assert valid.json()["deleted_total"] == 0  # No-op spy, not a real purge.
    assert purge_spy == [("conversations", DEMO_WORKSPACE_ID)]
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert len(session.exec(select(Conversation)).all()) == before


def test_stale_workspace_id_is_rejected_even_when_two_workspaces_share_the_phrase(
    client: TestClient, engine: Engine, purge_spy,
) -> None:
    endpoint = "/api/v1/data/purge"
    source = client.get("/api/v1/data/retention").json()
    with TenantSession(engine) as session:
        other = session.get(Workspace, ACME_WORKSPACE_ID)
        other.name = source["workspace_name"]
        session.add(other)
        session.commit()
    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": ACME_WORKSPACE_ID})
    assert switched.status_code == 200, switched.text
    target = client.get("/api/v1/data/retention").json()
    assert target["workspace_id"] == ACME_WORKSPACE_ID
    assert source["purge_confirmation_phrase"] == target["purge_confirmation_phrase"]

    response = client.post(endpoint, json={
        "workspace_id": source["workspace_id"],
        "confirmation": source["purge_confirmation_phrase"],
        "scope": "conversations",
    })
    assert response.status_code == 409, response.text
    assert "Active workspace changed" in response.json()["detail"]
    assert purge_spy == []

    valid = client.post(endpoint, json={
        "workspace_id": target["workspace_id"],
        "confirmation": target["purge_confirmation_phrase"],
        "scope": "campaigns",
    })
    assert valid.status_code == 200, valid.text
    assert purge_spy == [("campaigns", ACME_WORKSPACE_ID)]


def test_confirmation_is_typeable_for_legacy_workspace_names(
    client: TestClient, purge_spy,
) -> None:
    renamed = client.patch("/api/v1/auth/workspace", json={"name": "  Café\t Team\nΔ  "})
    assert renamed.status_code == 200, renamed.text
    config = client.get("/api/v1/data/retention").json()
    assert config["purge_confirmation_phrase"] == "PURGE Café Team Δ"

    result = client.post("/api/v1/data/purge", json={
        "confirmation": config["purge_confirmation_phrase"],
        "scope": "conversations",
    })
    assert result.status_code == 200  # Older exact-phrase clients omit the optional ID.
    assert purge_spy == [("conversations", DEMO_WORKSPACE_ID)]


def test_purge_deletes_real_rows_and_keeps_configuration(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        conversations = len(session.exec(select(Conversation)).all())
        agents = len(session.exec(select(Agent)).all())
    assert conversations > 0
    assert agents > 0

    response = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE Inni's workspace", "scope": "conversations"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == "conversations"
    assert body["deleted"]["conversations"] == conversations
    assert body["deleted_total"] >= conversations

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert len(session.exec(select(Conversation)).all()) == 0
        assert len(session.exec(select(Agent)).all()) == agents
        # Access and workspace records are never part of a purge.
        assert session.get(Workspace, DEMO_WORKSPACE_ID) is not None
        assert session.exec(select(User)).first() is not None

    export = client.get("/api/v1/data/export").json()
    assert export["counts"]["conversations"] == 0


def test_retention_read_and_update(client: TestClient, engine: Engine) -> None:
    current = client.get("/api/v1/data/retention")
    assert current.status_code == 200, current.text
    assert current.json()["retention_days"] == 90
    assert current.json()["storage"] == "workspaces.retention_days"
    assert current.json()["workspace_id"] == DEMO_WORKSPACE_ID

    updated = client.patch("/api/v1/data/retention", json={"retention_days": 30})
    assert updated.status_code == 200, updated.text
    assert updated.json()["retention_days"] == 30

    assert client.get("/api/v1/data/retention").json()["retention_days"] == 30
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        workspace = session.get(Workspace, DEMO_WORKSPACE_ID)
        assert workspace is not None
        assert workspace.retention_days == 30

    invalid = client.patch("/api/v1/data/retention", json={"retention_days": 0})
    assert invalid.status_code == 422


def test_viewer_cannot_export_or_purge(
    client: TestClient, anonymous_client: TestClient, purge_spy,
) -> None:
    phrase = client.get("/api/v1/data/retention").json()["purge_confirmation_phrase"]
    payload = {"confirmation": phrase, "scope": "conversations", "workspace_id": DEMO_WORKSPACE_ID}
    assert anonymous_client.post("/api/v1/data/purge", json=payload).status_code == 401

    login(client, "viewer@oneonelabs.dev")
    assert client.get("/api/v1/data/export").status_code == 403
    assert client.post("/api/v1/data/purge", json=payload).status_code == 403
    assert purge_spy == []


def _seed_campaign_purge_fixture(engine: Engine) -> tuple[str, tuple[int, ...]]:
    """Seed a campaign with terminal, queued and in-flight dispatch history."""

    from datetime import timedelta

    from tests.test_campaign_dispatch import FIXED_NOW, _seed_campaign

    campaign_id = "camp_purge"
    # Seed campaigns carry no dispatch rows, but keeping them would make the
    # exact removal counts harder to read. Drop them for this isolated test.
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        for existing in session.exec(select(OutboundCampaign)).all():
            session.delete(existing)
        session.commit()

    contacts = _seed_campaign(
        engine,
        campaign_id=campaign_id,
        phones=("4155553000", "4155553001", "4155553002", "4155553003"),
    )

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            CampaignDispatchRun(
                id="cdr_purge",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=campaign_id,
                action="run",
                status="succeeded",
                requested_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            CampaignDispatchJob(
                id="cdj_purge_terminal",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=campaign_id,
                contact_id=contacts[0],
                kind="run",
                status="terminal",
                eligible_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            CampaignDispatchJob(
                id="cdj_purge_queued",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=campaign_id,
                contact_id=contacts[1],
                run_id="cdr_purge",
                kind="run",
                status="queued",
                eligible_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            CampaignDispatchJob(
                id="cdj_purge_worker",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=campaign_id,
                contact_id=contacts[2],
                kind="run",
                status="queued",
                eligible_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            CampaignDispatchJob(
                id="cdj_purge_orphan",
                workspace_id=DEMO_WORKSPACE_ID,
                campaign_id=campaign_id,
                contact_id=contacts[3],
                kind="run",
                status="dialing",
                claim_token="claim_purge_orphan",
                claimed_by="dead-worker",
                lease_expires_at=FIXED_NOW + timedelta(seconds=60),
                eligible_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            Call(
                id="call_purge_terminal",
                workspace_id=DEMO_WORKSPACE_ID,
                phone_number_id="pn_01",
                to_number="4155553000",
                status="completed",
                outcome="Completed",
                campaign_id=campaign_id,
                started_at=FIXED_NOW,
                created_at=FIXED_NOW,
            )
        )
        session.add(
            Call(
                id="call_purge_orphan",
                workspace_id=DEMO_WORKSPACE_ID,
                phone_number_id="pn_01",
                to_number="4155553003",
                status="in_progress",
                outcome="Ringing",
                campaign_id=campaign_id,
                started_at=FIXED_NOW,
                created_at=FIXED_NOW,
            )
        )
        session.flush()

        terminal_attempt = CampaignAttempt(
            workspace_id=DEMO_WORKSPACE_ID,
            campaign_id=campaign_id,
            contact_id=contacts[0],
            job_id="cdj_purge_terminal",
            call_id="call_purge_terminal",
            attempt_number=1,
            status="terminal",
            outcome="Completed",
            ended_at=FIXED_NOW,
            created_at=FIXED_NOW,
            updated_at=FIXED_NOW,
        )
        orphan_attempt = CampaignAttempt(
            workspace_id=DEMO_WORKSPACE_ID,
            campaign_id=campaign_id,
            contact_id=contacts[3],
            job_id="cdj_purge_orphan",
            call_id="call_purge_orphan",
            attempt_number=1,
            status="dialing",
            outcome="Dialing",
            created_at=FIXED_NOW,
            updated_at=FIXED_NOW,
        )
        session.add(terminal_attempt)
        session.add(orphan_attempt)
        session.flush()

        terminal_call = session.get(Call, "call_purge_terminal")
        orphan_call = session.get(Call, "call_purge_orphan")
        assert terminal_call is not None and orphan_call is not None
        terminal_call.campaign_attempt_id = terminal_attempt.id
        orphan_call.campaign_attempt_id = orphan_attempt.id
        terminal_job = session.get(CampaignDispatchJob, "cdj_purge_terminal")
        orphan_job = session.get(CampaignDispatchJob, "cdj_purge_orphan")
        assert terminal_job is not None and orphan_job is not None
        terminal_job.attempt_id = terminal_attempt.id
        orphan_job.attempt_id = orphan_attempt.id
        session.add_all([terminal_call, orphan_call, terminal_job, orphan_job])
        session.commit()

    return campaign_id, contacts


def _start_worker_blocked_at_fence(
    engine: Engine, monkeypatch, job_id: str, dialer
) -> tuple[object, object, dict]:
    """Run ``process_job`` in a thread and park it at the final request fence."""

    from threading import Event, Thread

    import app.campaign_dispatch as dispatch
    from tests.test_campaign_dispatch import FIXED_NOW

    reached_fence = Event()
    release = Event()
    original = dispatch._locked_dispatch_job

    def gated_locked_dispatch_job(session, locked_job_id):
        if locked_job_id == job_id:
            reached_fence.set()
            assert release.wait(timeout=15), "worker was never released"
        return original(session, locked_job_id)

    monkeypatch.setattr(dispatch, "_locked_dispatch_job", gated_locked_dispatch_job)
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["result"] = dispatch.process_job(
                job_id,
                DEMO_WORKSPACE_ID,
                engine=engine,
                dialer=dialer,
                now=FIXED_NOW,
                publish=lambda *_: True,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
            outcome["error"] = exc

    thread = Thread(target=run, daemon=True)
    thread.start()
    assert reached_fence.wait(timeout=15), "worker never reached the dispatch fence"
    return thread, release, outcome


def test_campaign_purge_cancels_dispatch_and_preserves_calls(
    client: TestClient, engine: Engine, monkeypatch
) -> None:
    from tests.test_campaign_dispatch import (
        FIXED_NOW,
        _fake_dialer,
        _patch_clock,
    )

    _patch_clock(monkeypatch)
    campaign_id, contacts = _seed_campaign_purge_fixture(engine)
    assert len(contacts) == 4

    # A second workspace that must be completely untouched by the purge.
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(
            OutboundCampaign(
                id="camp_acme_purge",
                workspace_id=ACME_WORKSPACE_ID,
                name="Acme purge",
                agent_id="lead-qualification-agent",
                status="running",
                contacts=1,
                consent_confirmed=True,
                consent_source="Web form",
                consent_confirmed_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            CampaignContact(
                workspace_id=ACME_WORKSPACE_ID,
                campaign_id="camp_acme_purge",
                phone="4155559999",
                status="pending",
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.flush()
        acme_contact = session.exec(
            select(CampaignContact).where(
                CampaignContact.campaign_id == "camp_acme_purge"
            )
        ).one()
        session.add(
            CampaignDispatchJob(
                id="cdj_acme_purge",
                workspace_id=ACME_WORKSPACE_ID,
                campaign_id="camp_acme_purge",
                contact_id=acme_contact.id,
                kind="run",
                status="queued",
                eligible_at=FIXED_NOW,
                created_at=FIXED_NOW,
                updated_at=FIXED_NOW,
            )
        )
        session.add(
            Call(
                id="call_acme_purge",
                workspace_id=ACME_WORKSPACE_ID,
                phone_number_id="pn_acme",
                to_number="4155559999",
                status="completed",
                campaign_id="camp_acme_purge",
                started_at=FIXED_NOW,
                created_at=FIXED_NOW,
            )
        )
        session.commit()

    dialed: list[str] = []
    thread, release, outcome = _start_worker_blocked_at_fence(
        engine, monkeypatch, "cdj_purge_worker", _fake_dialer(dialed)
    )

    try:
        with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
            preserved_ids = {
                call.id
                for call in session.exec(
                    select(Call).where(Call.campaign_id == campaign_id)
                ).all()
            }
            worker_call = session.exec(
                select(Call).where(Call.to_number == "4155553002")
            ).one()
            # terminal history + orphan in-flight call + the parked worker's call
            assert preserved_ids == {
                "call_purge_terminal",
                "call_purge_orphan",
                worker_call.id,
            }

        response = client.post(
            "/api/v1/data/purge",
            json={"confirmation": "PURGE Inni's workspace", "scope": "campaigns"},
        )
        assert response.status_code == 200, response.text
    finally:
        release.set()
        thread.join(timeout=15)

    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"] == {"status": "cancelled", "reason": "claim_invalidated"}
    assert dialed == []

    body = response.json()
    assert body["scope"] == "campaigns"
    deleted = body["deleted"]
    assert deleted["campaigns"] == 1
    assert deleted["campaign_contacts"] == 4
    assert deleted["campaign_attempts"] == 3
    assert deleted["campaign_jobs"] == 4
    assert deleted["campaign_runs"] == 1
    assert body["dispositions"] == {"campaign_jobs_cancelled": 1, "campaign_in_flight": 2}
    assert body["unlinked"]["calls"] == 3
    assert body["deleted_total"] == sum(deleted.values()) == 13

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(OutboundCampaign, campaign_id) is None
        for model in (
            CampaignContact,
            CampaignAttempt,
            CampaignDispatchJob,
            CampaignDispatchRun,
        ):
            assert (
                session.exec(
                    select(model).where(model.campaign_id == campaign_id)
                ).all()
                == []
            )
        # No surviving call points at the deleted campaign or its attempts.
        assert (
            session.exec(select(Call).where(Call.campaign_id == campaign_id)).all()
            == []
        )
        for call_id in preserved_ids:
            call = session.get(Call, call_id)
            assert call is not None, f"{call_id} history was deleted"
            assert call.campaign_id is None
            assert call.campaign_attempt_id is None
        # The linked in-flight call was marked failed, not silently dropped.
        assert session.get(Call, "call_purge_orphan").status == "failed"
        assert session.get(Call, worker_call.id).status == "failed"
        # Terminal history is preserved as history.
        assert session.get(Call, "call_purge_terminal").status == "completed"

    # The other workspace is untouched.
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        assert session.get(OutboundCampaign, "camp_acme_purge") is not None
        assert (
            session.exec(
                select(CampaignContact).where(
                    CampaignContact.campaign_id == "camp_acme_purge"
                )
            ).all()
            != []
        )
        assert session.get(CampaignDispatchJob, "cdj_acme_purge") is not None
        acme_call = session.get(Call, "call_acme_purge")
        assert acme_call is not None
        assert acme_call.campaign_id == "camp_acme_purge"

    # A repeat purge removes nothing and reports zero counts.
    repeat = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE Inni's workspace", "scope": "campaigns"},
    )
    assert repeat.status_code == 200, repeat.text
    repeat_deleted = repeat.json()["deleted"]
    assert repeat_deleted["campaigns"] == 0
    assert repeat_deleted["campaign_contacts"] == 0
    assert repeat_deleted["campaign_attempts"] == 0
    assert repeat_deleted["campaign_jobs"] == 0
    assert repeat_deleted["campaign_runs"] == 0
    assert repeat.json()["dispositions"] == {"campaign_jobs_cancelled": 0, "campaign_in_flight": 0}
    assert repeat.json()["unlinked"].get("calls", 0) == 0


def test_purge_all_still_removes_calls_and_keeps_workspace(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        calls_before = len(session.exec(select(Call)).all())
        campaigns_before = len(session.exec(select(OutboundCampaign)).all())
    assert calls_before > 0
    assert campaigns_before > 0

    response = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE Inni's workspace", "scope": "all"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == "all"
    assert body["deleted"]["calls"] == calls_before
    assert body["deleted"]["campaigns"] == campaigns_before

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.exec(select(Call)).all() == []
        assert session.exec(select(OutboundCampaign)).all() == []
        assert session.exec(select(CampaignContact)).all() == []
        assert session.get(Workspace, DEMO_WORKSPACE_ID) is not None
        assert session.exec(select(User)).first() is not None


def test_knowledge_purge_records_revocation_without_clearing_webhook_cutoff(
    client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(WorkspacePurgeMarker(workspace_id=DEMO_WORKSPACE_ID))
        session.commit()

    purged = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE Inni's workspace", "scope": "knowledge"},
    )
    assert purged.status_code == 200, purged.text
    assert purged.json()["deleted"]["knowledge_documents"] >= 1

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        marker = session.get(WorkspacePurgeMarker, DEMO_WORKSPACE_ID)
        assert marker is not None
        assert marker.knowledge_revoked_at is not None
        # A knowledge-only purge must not record a webhook cutoff.
        assert marker.webhook_cutoff_at is None

    # A narrower purge never clears the knowledge revocation boundary.
    assert (
        client.post(
            "/api/v1/data/purge",
            json={"confirmation": "PURGE Inni's workspace", "scope": "conversations"},
        ).status_code
        == 200
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        marker = session.get(WorkspacePurgeMarker, DEMO_WORKSPACE_ID)
        assert marker is not None
        assert marker.knowledge_revoked_at is not None
        assert marker.webhook_cutoff_at is None

    # A full purge records the webhook boundary without dropping knowledge.
    assert (
        client.post(
            "/api/v1/data/purge",
            json={"confirmation": "PURGE Inni's workspace", "scope": "all"},
        ).status_code
        == 200
    )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        marker = session.get(WorkspacePurgeMarker, DEMO_WORKSPACE_ID)
        assert marker is not None
        assert marker.knowledge_revoked_at is not None
        assert marker.webhook_cutoff_at is not None


def test_full_purge_removes_call_anchored_recording_rows(
    client: TestClient, engine: Engine
) -> None:
    """A full purge must not leave policies/consent evidence pointing at calls."""

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(
            Call(
                id="call_purge_recording",
                workspace_id=DEMO_WORKSPACE_ID,
                phone_number_id="pn_01",
                to_number="4155557777",
                status="completed",
            )
        )
        session.add(
            CallRecordingPolicy(
                id="crp_purge_recording",
                workspace_id=DEMO_WORKSPACE_ID,
                call_id="call_purge_recording",
                phone_number_id="pn_01",
                status="withdrawn",
            )
        )
        session.add(
            RecordingConsentEvent(
                id="rce_purge_recording",
                workspace_id=DEMO_WORKSPACE_ID,
                policy_id="crp_purge_recording",
                call_id="call_purge_recording",
                event_type="disclosure",
                method="voice",
                event_key="rce_purge_recording_key",
            )
        )
        session.commit()

    response = client.post(
        "/api/v1/data/purge",
        json={"confirmation": "PURGE Inni's workspace", "scope": "all"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["deleted"]["call_recording_policies"] >= 1
    assert response.json()["deleted"]["recording_consent_events"] >= 1

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        assert session.get(Call, "call_purge_recording") is None
        assert session.get(CallRecordingPolicy, "crp_purge_recording") is None
        assert session.get(RecordingConsentEvent, "rce_purge_recording") is None

