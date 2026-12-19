from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.core.db import TenantSession
from app.models import Agent, Conversation
from app.seed import DEMO_WORKSPACE_ID

FULL = "/api/v1/conversations"
INBOX = f"{FULL}/inbox/summaries"
AGENT = "hotel-reservation-agent"
STARTED = datetime(2098, 1, 2, tzinfo=UTC)


def test_inbox_projects_a_page_without_reading_transcripts(
    client: TestClient, engine: Engine
) -> None:
    rows = []
    for index in range(50):
        rows.append(
            Conversation(
                id=f"projection-inbox-{index:02d}",
                agent_id=AGENT,
                agent_name="Fictional Inbox Agent",
                user_name=f"Fictional Caller {index:02d}",
                user_email=f"example-{index:02d}@example.invalid",
                started_at=STARTED,
                channel="Phone",
                sentiment="positive",
                outcome="Resolved",
                summary="Fixture search marker",
                tags=["fixture"],
                cost=0.08,
                llm_cost=0.02,
                duration_sec=65,
                score=83,
                transcript=[
                    {
                        "id": f"fixture-turn-{turn}",
                        "role": "agent" if turn % 2 == 0 else "user",
                        "text": f"PRIVATE-FIXTURE-{index:02d}-{turn} " + "fictitious " * 378,
                    }
                    for turn in range(2)
                ],
                evaluation={"task_completion": 83, "tone": 81, "accuracy": 84},
            )
        )
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all(rows)
        session.commit()

    params = {"q": "fixture search marker", "agent_id": AGENT, "limit": 50}
    conversations_sql = []

    def capture(_conn, _cursor, statement, _params, _context, _executemany):
        sql = " ".join(statement.lower().split())
        if " from conversations" in sql:
            conversations_sql.append(sql)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        projected = client.get(INBOX, params=params)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert projected.status_code == 200, projected.text
    assert projected.headers["Cache-Control"] == "private, no-store"
    assert len(conversations_sql) == 2  # Count and one projected select, no per-row loads.
    assert all("workspace_id" in sql and "transcript" not in sql for sql in conversations_sql)
    assert len(projected.content) < 50 * 1024
    assert b"PRIVATE-FIXTURE-" not in projected.content
    listing = projected.json()
    assert listing["total"] == 50 and listing["offset"] == 0 and listing["limit"] == 50
    assert len(listing["items"]) == 50

    # Preserve the legacy JSON and verify all metadata the existing inspector,
    # filters and CSV export need is present without transcript bodies.
    legacy = client.get(FULL, params=params)
    assert legacy.status_code == 200, legacy.text
    assert len(legacy.content) > 400 * 1024
    assert listing["items"] == [
        {k: v for k, v in item.items() if k not in {"transcript", "created_at"}}
        for item in legacy.json()["items"]
    ]
    selected = listing["items"][12]
    assert selected["user_email"].endswith("@example.invalid")
    assert selected["evaluation"]["tone"] == 81
    full_detail = client.get(f"{FULL}/{selected['id']}")
    assert full_detail.status_code == 200
    assert f"PRIVATE-FIXTURE-{selected['id'][-2:]}-0" in full_detail.json()["transcript"][0]["text"]


def test_inbox_filters_before_page_and_keeps_tenant_scope(
    client: TestClient, anonymous_client: TestClient, engine: Engine
) -> None:
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        for key, channel, outcome, sentiment, tags in [
            ("a", "Phone", "Resolved", "positive", []),
            ("b", "Phone", "Resolved", "positive", []),
            ("c", "Phone", "Resolved", "positive", ["preview"]),
            ("d", "Phone", "Resolved", "negative", []),
            ("e", "Phone", "Escalated", "positive", []),
            ("f", "Web", "Resolved", "positive", []),
            ("g", "Phone", "Resolved", "positive", ["customer preview"]),
        ]:
            session.add(Conversation(
                id=f"projection-filter-{key}", agent_id=AGENT, agent_name="Inbox fixture",
                summary="Short search marker", channel=channel, outcome=outcome,
                sentiment=sentiment, tags=tags, started_at=STARTED,
            ))
        session.commit()
    with TenantSession(engine, workspace_id="ws_acme") as session:
        session.add(Agent(id="fixture-acme-agent", name="Acme fixture", initials="A"))
        session.flush()
        session.add(Conversation(
            id="projection-other-tenant", agent_id="fixture-acme-agent",
            agent_name="Acme fixture", summary="Short search marker", channel="Phone",
            outcome="Resolved", sentiment="positive", started_at=STARTED,
            transcript=[{"id": "fixture", "role": "user", "text": "Other tenant fixture"}],
        ))
        session.commit()

    params = {
        "q": "SHORT SEARCH MARKER", "channel": "Phone", "outcome": "Resolved",
        "sentiment": "positive", "include_previews": False, "sort_order": "oldest",
        "limit": 2, "offset": 1,
    }
    result = client.get(INBOX, params=params)
    assert result.status_code == 200, result.text
    assert result.json()["total"] == 3
    assert [item["id"] for item in result.json()["items"]] == [
        "projection-filter-b", "projection-filter-g",
    ]
    preview = client.get(INBOX, params={**params, "include_previews": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["total"] == 4
    assert [item["id"] for item in preview.json()["items"]] == [
        "projection-filter-b", "projection-filter-c",
    ]
    assert client.get(f"{FULL}/projection-other-tenant").status_code == 404
    assert anonymous_client.get(INBOX, params=params).status_code == 401
    assert anonymous_client.get(f"{FULL}/projection-filter-a").status_code == 401

    switched = client.post("/api/v1/auth/workspace", json={"workspace_id": "ws_acme"})
    assert switched.status_code == 200, switched.text
    acme = client.get(INBOX, params={**params, "offset": 0})
    assert acme.status_code == 200, acme.text
    assert acme.json()["total"] == 1
    assert [item["id"] for item in acme.json()["items"]] == ["projection-other-tenant"]
    assert client.get(f"{FULL}/projection-other-tenant").status_code == 200
