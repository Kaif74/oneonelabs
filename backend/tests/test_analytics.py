from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import analytics
from app.core.db import TenantSession, get_session
from app.main import create_app
from app.models import (
    Agent,
    AnalyticsDaily,
    Call,
    Conversation,
    PhoneNumber,
    RuntimeSession,
    Tool,
    ToolCall,
)
from app.seed import DEMO_WORKSPACE_ID
from tests.conftest import ACME_WORKSPACE_ID, OWNER_EMAIL, TEST_PASSWORD, seed_test_accounts


def test_workspace_overview(client: TestClient) -> None:
    response = client.get("/api/v1/analytics/overview")
    assert response.status_code == 200
    body = response.json()

    assert body["days"] == 7
    assert len(body["series"]) == 7
    assert len(body["stats"]) == 6
    assert {stat["key"] for stat in body["stats"]} == {
        "conversations",
        "avg_duration",
        "total_cost",
        "avg_cost",
        "llm_cost",
        "avg_llm_cost",
    }

    summary = body["summary"]
    assert summary["conversations"] == sum(point["conversations"] for point in body["series"])
    assert summary["conversations"] == sum(agent["conversations"] for agent in body["by_agent"])
    assert 60 <= summary["success_rate"] <= 100
    assert summary["total_cost"] > 0
    assert summary["calls"] >= 1
    assert summary["tools"] == 7
    assert summary["channels"] == 5
    assert summary["campaigns_active"] == 1

    assert len(body["by_agent"]) == 4
    hotel = body["by_agent"][0]
    assert hotel["id"] == "hotel-reservation-agent"
    assert hotel["conversations"] == sum(hotel["trend"]) > 0
    assert len(hotel["trend"]) == 7

    assert any(item["label"] == "Booked" for item in body["outcomes"])
    assert 0 < sum(item["value"] for item in body["outcomes"]) <= summary["conversations"]
    assert len(body["evaluations"]) == 5


def test_timeseries_and_agent_analytics(client: TestClient) -> None:
    series = client.get(
        "/api/v1/analytics/timeseries",
        params={"days": 14, "agent_id": "hotel-reservation-agent"},
    )
    assert series.status_code == 200
    body = series.json()
    assert body["days"] == 14
    assert len(body["series"]) == 14
    assert len(body["stats"]) == 6

    agents = client.get("/api/v1/analytics/agents").json()
    assert len(agents) == 4
    assert agents[0]["conversations"] >= agents[-1]["conversations"]

    detail = client.get("/api/v1/analytics/agents/hotel-reservation-agent")
    assert detail.status_code == 200
    agent = detail.json()
    assert agent["agent_name"] == "Hotel Reservation Agent"
    assert agent["summary"]["conversations"] == agents[0]["conversations"]
    assert agent["summary"]["tests"] == 5
    assert agent["summary"]["channels"] == 1
    assert agent["summary"]["tools"] == 3
    assert agent["summary"]["campaigns_active"] == 0
    assert len(agent["series"]) == 7
    assert len(agent["stats"]) == 6
    labels = {item["label"] for item in agent["cost_breakdown"]}
    assert labels <= {"LLM inference", "Telephony", "Unclassified"}
    assert not labels & {"Speech to text", "Text to speech", "Platform"}
    assert round(sum(item["value"] for item in agent["cost_breakdown"])) == 100
    assert 0 < sum(item["value"] for item in agent["outcomes"]) <= agent["summary"]["conversations"]
    assert agent["latency"] == {
        "stt_ms": 0,
        "llm_ms": 0,
        "tts_ms": 0,
        "total_ms": 0,
        "available": False,
    }
    assert agent["sentiment"]["positive"] > 0

    missing = client.get("/api/v1/analytics/agents/missing")
    assert missing.status_code == 404

    invalid = client.get("/api/v1/analytics/overview", params={"days": 0})
    assert invalid.status_code == 422


def test_analytics_health_reads_snapshot_state(client: TestClient) -> None:
    response = client.get("/api/v1/analytics/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["module"] == "analytics"
    assert body["snapshots"] >= 1


@pytest.fixture
def unseeded_analytics():
    """Exercise the actual HTTP routes, auth cookie, and tenant-scoped queries."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_test_accounts(session)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all([Agent(id="alpha", name="Alpha"), Agent(id="beta", name="Beta")])
        session.commit()
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(Agent(id="other", name="Other workspace"))
        session.commit()

    def override_session():
        with TenantSession(engine) as session:
            yield session

    app = create_app(init_storage=False, engine=engine)
    app.dependency_overrides[get_session] = override_session
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"email": OWNER_EMAIL, "password": TEST_PASSWORD},
            )
            assert login.status_code == 200, login.text
            yield client, engine
    finally:
        engine.dispose()


def conversation(id, started_at, *, agent_id="alpha", **kwargs):
    return Conversation(
        id=id,
        agent_id=agent_id,
        agent_name=agent_id.title(),
        started_at=started_at,
        **kwargs,
    )


def test_real_history_rolls_into_overview_and_agent_windows(unseeded_analytics, monkeypatch):
    client, engine = unseeded_analytics
    now = datetime(2040, 2, 29, 23, 58, tzinfo=UTC)
    monkeypatch.setattr(analytics, "utcnow", lambda: now)
    today = now.replace(hour=0, minute=0)
    current_start = today - timedelta(days=2)
    previous_start = current_start - timedelta(days=3)
    microsecond = timedelta(microseconds=1)

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all(
            [
                conversation("too-old", previous_start - microsecond, cost=1000),
                conversation(
                    "previous-first",
                    previous_start,
                    outcome="Completed",
                    tags=["booking"],
                ),
                conversation(
                    "previous-last",
                    current_start - microsecond,
                    agent_id="beta",
                    outcome="Escalated",
                    tags=["booking"],
                ),
                conversation(
                    "current-first",
                    current_start,
                    outcome="Booked",
                    duration_sec=15,
                    cost=2,
                    llm_cost=0.4,
                    score=100,
                    sentiment="positive",
                    tags=["booking"],
                ),
                conversation(
                    "yesterday",
                    today - timedelta(hours=5),
                    outcome="Escalated",
                    duration_sec=9,
                    cost=1.25,
                    llm_cost=0.1,
                    score=60,
                    sentiment="negative",
                    tags=["support"],
                ),
                conversation(
                    "current-today",
                    today + timedelta(hours=22),
                    agent_id="beta",
                    outcome="Completed",
                    duration_sec=6,
                    cost=3,
                    llm_cost=0.7,
                    tags=["booking"],
                ),
                conversation("future", today + timedelta(days=1), cost=1000),
                conversation("preview-current", today, tags=["preview", "booking"], cost=1000),
                conversation(
                    "preview-previous",
                    previous_start,
                    tags=["preview", "booking"],
                    cost=1000,
                ),
                PhoneNumber(id="test-number", number="+15550100000", label="Synthetic number"),
            ]
        )
        session.flush()
        session.add_all(
            [
                Call(
                    id="linked",
                    phone_number_id="test-number",
                    agent_id="alpha",
                    conversation_id="current-first",
                    started_at=current_start,
                    cost=2,
                ),
                Call(
                    id="unlinked",
                    phone_number_id="test-number",
                    agent_id="beta",
                    started_at=today,
                    cost=0.75,
                    status="failed",
                ),
                Call(
                    id="call-future",
                    phone_number_id="test-number",
                    agent_id="beta",
                    started_at=today + timedelta(days=1),
                    cost=1000,
                ),
                RuntimeSession(id="real-alpha", agent_id="alpha", conversation_id="current-first"),
                RuntimeSession(id="real-beta", agent_id="beta", conversation_id="current-today"),
                RuntimeSession(
                    id="preview-alpha",
                    agent_id="alpha",
                    conversation_id="preview-current",
                    preview=True,
                ),
            ]
        )
        session.commit()
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add(conversation("other-workspace", today, agent_id="other", cost=1000))
        session.commit()

    # Workspace and by-agent totals reuse the same projected rows instead of
    # reloading each agent (or loading the transcripts) for the dashboards.
    conversation_queries = []

    def track_query(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "from conversations " in " ".join(statement.lower().split()):
            conversation_queries.append(statement)

    event.listen(engine, "before_cursor_execute", track_query)
    try:
        response = client.get("/api/v1/analytics/overview", params={"days": 3})
    finally:
        event.remove(engine, "before_cursor_execute", track_query)
    assert response.status_code == 200, response.text
    assert len(conversation_queries) == 1
    assert "transcript" not in conversation_queries[0].lower()
    overview = response.json()
    assert [(row["date"], row["conversations"], row["calls"]) for row in overview["series"]] == [
        ("2040-02-27", 1, 1),
        ("2040-02-28", 1, 0),
        ("2040-02-29", 1, 1),
    ]
    summary = overview["summary"]
    assert summary["conversations"] == 3
    assert summary["conversations_change"] == 50.0
    assert summary["success_rate"] == 66.7
    assert summary["success_change"] == 16.7
    assert summary["avg_duration_sec"] == 10.0
    assert summary["llm_cost"] == 1.2
    assert summary["total_cost"] == 7.0
    assert summary["calls_cost"] == 0.75
    assert summary["connect_rate"] == 50.0
    assert summary["active_conversations"] == 2
    assert summary["csat"] == 4.0
    assert sum(item["value"] for item in overview["outcomes"]) == 3
    assert [item["id"] for item in overview["evaluations"]] == ["yesterday", "current-first"]
    assert {topic["label"]: (topic["count"], topic["change"]) for topic in overview["topics"]} == {
        "Room availability": (2, 0),
        "Support triage": (1, 1),
    }
    assert {
        agent["id"]: (agent["conversations"], agent["trend"]) for agent in overview["by_agent"]
    } == {"alpha": (2, [1, 1, 0]), "beta": (1, [0, 0, 1])}

    agent = client.get("/api/v1/analytics/agents/alpha", params={"days": 3}).json()
    assert agent["summary"]["conversations"] == 2
    assert agent["summary"]["conversations_change"] == 100.0
    assert agent["summary"]["total_cost"] == 3.25
    assert agent["summary"]["calls"] == 1
    assert agent["summary"]["active_conversations"] == 1
    timeseries = client.get(
        "/api/v1/analytics/timeseries", params={"days": 3, "agent_id": "alpha"}
    ).json()
    assert timeseries["series"] == agent["series"]
    assert client.get("/api/v1/analytics/agents/other").status_code == 404
    assert client.get("/api/v1/analytics/health").json()["snapshots"] == 0


def test_snapshot_fallback_does_not_double_count_in_either_window(unseeded_analytics, monkeypatch):
    client, engine = unseeded_analytics
    today = datetime(2040, 3, 2, tzinfo=UTC)
    monkeypatch.setattr(analytics, "utcnow", lambda: today)
    current = today - timedelta(days=2)
    preview_day = today - timedelta(days=1)
    previous = current - timedelta(days=1)
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all(
            [
                conversation("real-current", current, cost=2),
                conversation("real-previous", previous, cost=1),
                conversation("preview-only", preview_day, agent_id="beta", tags=["preview"]),
                AnalyticsDaily(
                    agent_id="alpha",
                    day=current.date().isoformat(),
                    conversations=100,
                    cost=100,
                ),
                AnalyticsDaily(
                    agent_id="alpha",
                    day=previous.date().isoformat(),
                    conversations=100,
                    cost=100,
                ),
                AnalyticsDaily(agent_id="beta", day=current.date().isoformat(), conversations=3),
                AnalyticsDaily(agent_id="beta", day=previous.date().isoformat(), conversations=2),
                AnalyticsDaily(
                    agent_id="beta", day=preview_day.date().isoformat(), conversations=100
                ),
                AnalyticsDaily(agent_id="beta", day=today.date().isoformat(), conversations=100),
            ]
        )
        session.commit()

    result = client.get("/api/v1/analytics/overview", params={"days": 3}).json()
    assert result["summary"]["conversations"] == 4
    assert result["summary"]["conversations_change"] == 33.3
    assert result["summary"]["total_cost"] == 2
    assert result["summary"]["cost_change"] == 100.0
    assert [bucket["conversations"] for bucket in result["series"]] == [4, 0, 0]
    assert {item["id"]: item["conversations"] for item in result["by_agent"]} == {
        "alpha": 1,
        "beta": 3,
    }


def test_daily_windows_are_anchored_once_in_utc(unseeded_analytics, monkeypatch):
    client, engine = unseeded_analytics
    # UTC is still February 29 even though local time has crossed into March.
    now = datetime(2040, 3, 1, 0, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    timestamps = iter([now])
    monkeypatch.setattr(analytics, "utcnow", lambda: next(timestamps))
    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all(
            [
                conversation("utc-today", datetime(2040, 2, 29, tzinfo=UTC)),
                conversation("utc-tomorrow", datetime(2040, 3, 1, tzinfo=UTC)),
            ]
        )
        session.commit()
    result = client.get("/api/v1/analytics/overview", params={"days": 1}).json()
    assert (
        datetime.fromisoformat(result["generated_at"]).astimezone(UTC).date()
        == now.astimezone(UTC).date()
    )
    assert [(row["date"], row["conversations"]) for row in result["series"]] == [("2040-02-29", 1)]


def test_tool_and_campaign_counters_keep_scope_without_loading_payloads(
    unseeded_analytics, monkeypatch,
):
    client, engine = unseeded_analytics
    now = datetime(2040, 3, 5, 14, tzinfo=UTC)
    monkeypatch.setattr(analytics, "utcnow", lambda: now)
    first_day = now.replace(hour=0) - timedelta(days=2)
    end = now.replace(hour=0) + timedelta(days=1)
    just_before = first_day - timedelta(microseconds=1)

    def call(id, agent, start, outcome, *, status="completed", campaign=True):
        return Call(
            id=id,
            agent_id=agent,
            phone_number_id="main-line" if agent != "other" else "other-line",
            started_at=start,
            outcome=outcome,
            status=status,
            summary="Outbound campaign [fictional] result" if campaign else "Fictional inbound",
            transfer_state={"fixture": "not needed for counters"},
        )

    def tool_call(agent, date, status, *, tool_id="main-tool"):
        return ToolCall(
            agent_id=agent, tool_id=tool_id, tool_name="Fictional tool", status=status,
            created_at=date, arguments={"note": "synthetic input"},
            response_json={"note": "synthetic output"},
        )

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add_all([
            PhoneNumber(id="main-line", number="+12025550101", label="Fictional number"),
            Tool(id="main-tool", name="Fictional tool"),
        ])
        session.flush()
        session.add_all([
            tool_call("alpha", first_day, "success"),
            tool_call("alpha", now, "error"),
            tool_call("beta", now, "success"),
            tool_call("alpha", just_before, "error"),
            tool_call("alpha", end, "error"),
            # Campaign counters have always included historic records, and
            # the meeting outcome is independent from completed call status.
            call("historic", "alpha", now - timedelta(days=30), "Booked"),
            call("status", "alpha", now, "Qualified", status="failed"),
            call("case", "alpha", now, "booked"),
            call("ordinary", "beta", now, "Booked", campaign=False),
            call("meeting", "beta", now, "Meeting booked"),
        ])
        session.commit()
    with TenantSession(engine, workspace_id=ACME_WORKSPACE_ID) as session:
        session.add_all([
            PhoneNumber(id="other-line", number="+12025550102", label="Fictional other number"),
            Tool(id="other-tool", name="Fictional other tool"),
        ])
        session.flush()
        session.add_all([
            tool_call("other", now, "error", tool_id="other-tool"),
            call("other-campaign", "other", now, "Booked"),
        ])
        session.commit()

    queries = []

    def observe(_conn, _cursor, statement, _parameters, _context, _executemany):
        queries.append(" ".join(statement.lower().split()))

    event.listen(engine, "before_cursor_execute", observe)
    try:
        overview = client.get("/api/v1/analytics/overview", params={"days": 3})
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert overview.status_code == 200, overview.text
    summary = overview.json()["summary"]
    assert (
        summary["tool_error_rate"], summary["campaign_reached"], summary["campaign_meetings"]
    ) == (33.3, 3, 3)
    detail = client.get("/api/v1/analytics/agents/alpha", params={"days": 3})
    assert detail.status_code == 200, detail.text
    summary = detail.json()["summary"]
    assert (
        summary["tool_error_rate"], summary["campaign_reached"], summary["campaign_meetings"]
    ) == (50.0, 2, 2)
    assert client.get("/api/v1/analytics/agents/other").status_code == 404

    with TenantSession(engine, workspace_id=DEMO_WORKSPACE_ID) as session:
        session.add(tool_call("beta", now, "error"))
        session.commit()
    updated = client.get("/api/v1/analytics/overview", params={"days": 3})
    assert updated.status_code == 200, updated.text
    assert updated.json()["summary"]["tool_error_rate"] == 50.0

    tools = [sql for sql in queries if " from tool_calls " in sql]
    campaigns = [sql for sql in queries if " from calls " in sql and "calls.summary like" in sql]
    assert len(tools) == len(campaigns) == 1
    for sql in (*tools, *campaigns):
        projection = sql.split(" from ", 1)[0]
        assert "count(" in projection
        assert not {"arguments", "response_json", "response_body", "transfer_state"} & set(
            projection.replace(".", " ").replace(",", " ").split()
        )
