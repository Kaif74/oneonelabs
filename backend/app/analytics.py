from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import case, func
from sqlalchemy.orm import load_only
from sqlmodel import Session, col, select

from app.models import (
    Agent,
    AgentTest,
    AnalyticsDaily,
    Call,
    ChannelDeployment,
    Conversation,
    OutboundCampaign,
    RuntimeSession,
    Tool,
    ToolCall,
    utcnow,
)
from app.schemas import (
    AgentAnalytics,
    AnalyticsAgentRead,
    AnalyticsCostSlice,
    AnalyticsEvaluation,
    AnalyticsLatency,
    AnalyticsOutcome,
    AnalyticsPoint,
    AnalyticsSentiment,
    AnalyticsStat,
    AnalyticsSummary,
    AnalyticsTopic,
    WorkspaceAnalytics,
)
from app.services import CAMPAIGN_SUMMARY_PREFIX, MEETING_OUTCOMES

SUCCESS_OUTCOMES = {
    "Booked",
    "Resolved",
    "Info",
    "Demo booked",
    "Completed",
    "Qualified",
}
CHANNEL_TAGS = {"web", "phone", "whatsapp", "sms", "slack", "email", "telegram", "teams"}
OUTCOME_TAGS = {"resolved", "escalated", "abandoned"}
OUTCOME_ORDER = [
    "Booked",
    "Resolved",
    "Info",
    "Demo booked",
    "Qualified",
    "Escalated",
    "Not qualified",
    "Abandoned",
    "In progress",
]
TOPIC_LABELS = {
    "booking": "Room availability",
    "cancellation": "Cancellations",
    "faq": "Policies & FAQ",
    "billing": "Billing",
    "transfer": "Transfers",
    "demo": "Demo booking",
    "qualified": "Lead qualification",
    "sales": "Outbound sales",
    "support": "Support triage",
    "pets": "Pets",
    "parking": "Parking & transit",
}


@dataclass
class Bucket:
    conversations: int = 0
    successful: int = 0
    duration_sum: float = 0
    cost: float = 0
    llm_cost: float = 0
    csat_weight: float = 0
    csat_count: int = 0
    calls: int = 0
    connected_calls: int = 0
    calls_cost: float = 0

    def add(self, other: "Bucket") -> None:
        self.conversations += other.conversations
        self.successful += other.successful
        self.duration_sum += other.duration_sum
        self.cost += other.cost
        self.llm_cost += other.llm_cost
        self.csat_weight += other.csat_weight
        self.csat_count += other.csat_count
        self.calls += other.calls
        self.connected_calls += other.connected_calls
        self.calls_cost += other.calls_cost

    @property
    def avg_duration(self) -> float:
        return self.duration_sum / self.conversations if self.conversations else 0

    @property
    def success_rate(self) -> float:
        return self.successful / self.conversations * 100 if self.conversations else 0

    @property
    def csat(self) -> float:
        return self.csat_weight / self.csat_count if self.csat_count else 0

    @property
    def total_cost(self) -> float:
        return self.cost + self.calls_cost

    @property
    def avg_cost(self) -> float:
        return self.total_cost / self.conversations if self.conversations else 0

    @property
    def avg_llm_cost(self) -> float:
        return self.llm_cost / self.conversations if self.conversations else 0


@dataclass
class WindowMetrics:
    current: Bucket = field(default_factory=Bucket)
    previous: Bucket = field(default_factory=Bucket)
    current_days: dict[date, Bucket] = field(default_factory=dict)


@dataclass(frozen=True)
class AnalyticsWindow:
    generated_at: datetime
    days: int

    @property
    def today(self) -> date:
        return self.generated_at.date()

    @property
    def current_start(self) -> date:
        return self.today - timedelta(days=self.days - 1)

    @property
    def previous_start(self) -> date:
        return self.current_start - timedelta(days=self.days)

    @property
    def end(self) -> date:
        """Exclusive end, including today's UTC day."""
        return self.today + timedelta(days=1)


@dataclass
class WindowRows:
    by_agent_day: dict[str | None, dict[date, Bucket]] = field(default_factory=dict)
    current_conversations: list[Conversation] = field(default_factory=list)
    previous_conversations: list[Conversation] = field(default_factory=list)

    def buckets_for(self, agent_id: str | None) -> dict[date, Bucket]:
        return self.by_agent_day.setdefault(agent_id, {})


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def _as_utc(value: datetime) -> datetime:
    # SQLite returns naive values for timestamps stored in UTC; PostgreSQL
    # may return aware values in the connection's time zone.
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _change(current: float, previous: float) -> float:
    if previous == 0:
        return 0.0
    return round((current - previous) / previous * 100, 1)


def _day_label(day: date) -> str:
    return day.strftime("%a")


def _load_rows(
    session: Session, window: AnalyticsWindow, agent_id: str | None = None
) -> WindowRows:
    start = _day_start(window.previous_start)
    end = _day_start(window.end)
    rows = WindowRows()
    # Fetch only the fields used by analytics, not potentially large transcripts.
    conversations = (
        select(Conversation)
        .options(
            load_only(
                Conversation.agent_id,
                Conversation.agent_name,
                Conversation.user_name,
                Conversation.started_at,
                Conversation.outcome,
                Conversation.sentiment,
                Conversation.duration_sec,
                Conversation.cost,
                Conversation.llm_cost,
                Conversation.tags,
                Conversation.score,
                Conversation.summary,
            )
        )
        .where(Conversation.started_at >= start, Conversation.started_at < end)
        .order_by(col(Conversation.started_at).desc(), col(Conversation.id).desc())
    )
    snapshots = select(AnalyticsDaily).where(
        AnalyticsDaily.day >= window.previous_start.isoformat(),
        AnalyticsDaily.day < window.today.isoformat(),
    )
    calls = (
        select(Call)
        .options(
            load_only(Call.agent_id, Call.started_at, Call.status, Call.conversation_id, Call.cost)
        )
        .where(Call.started_at >= start, Call.started_at < end)
    )
    if agent_id is not None:
        conversations = conversations.where(Conversation.agent_id == agent_id)
        snapshots = snapshots.where(AnalyticsDaily.agent_id == agent_id)
        calls = calls.where(Call.agent_id == agent_id)

    for conversation in session.exec(conversations):
        day = _as_utc(conversation.started_at).date()
        bucket = rows.buckets_for(conversation.agent_id).setdefault(day, Bucket())
        if "preview" in conversation.tags:
            continue
        if day >= window.current_start:
            rows.current_conversations.append(conversation)
        else:
            rows.previous_conversations.append(conversation)
        bucket.conversations += 1
        bucket.successful += int(conversation.outcome in SUCCESS_OUTCOMES)
        bucket.duration_sum += conversation.duration_sec
        bucket.cost += conversation.cost
        bucket.llm_cost += conversation.llm_cost
        if conversation.score > 0:
            bucket.csat_weight += conversation.score / 20
            bucket.csat_count += 1

    for snapshot in session.exec(snapshots):
        # Snapshot and persisted rows have no membership link; combining both
        # can count the same activity twice. Actual rows (even if only previews)
        # are authoritative per agent/day. Keep snapshots for older seed-only days.
        rows.buckets_for(snapshot.agent_id).setdefault(
            date.fromisoformat(snapshot.day),
            Bucket(
                conversations=snapshot.conversations,
                successful=snapshot.successful,
                duration_sum=snapshot.avg_duration_sec * snapshot.conversations,
                cost=snapshot.cost,
                llm_cost=snapshot.llm_cost,
                csat_weight=snapshot.csat * snapshot.conversations,
                csat_count=snapshot.conversations,
            ),
        )

    for call in session.exec(calls):
        day = _as_utc(call.started_at).date()
        bucket = rows.buckets_for(call.agent_id).setdefault(day, Bucket())
        bucket.calls += 1
        bucket.connected_calls += int(call.status == "completed")
        # Linked call spend is represented in the conversation's cost.
        if not call.conversation_id:
            bucket.calls_cost += call.cost
    return rows


def _metrics(
    rows: WindowRows, window: AnalyticsWindow, agent_id: str | None = None
) -> WindowMetrics:
    metrics = WindowMetrics()
    sources = (
        rows.by_agent_day.values() if agent_id is None else (rows.by_agent_day.get(agent_id, {}),)
    )
    current_start = window.current_start
    for days in sources:
        for day, bucket in days.items():
            if day >= current_start:
                metrics.current.add(bucket)
                metrics.current_days.setdefault(day, Bucket()).add(bucket)
            else:
                metrics.previous.add(bucket)
    return metrics



def _series(metrics: WindowMetrics, window: AnalyticsWindow) -> list[AnalyticsPoint]:
    points: list[AnalyticsPoint] = []
    for offset in range(window.days):
        day = window.current_start + timedelta(days=offset)
        bucket = metrics.current_days.get(day, Bucket())
        points.append(
            AnalyticsPoint(
                date=day.isoformat(),
                label=_day_label(day),
                conversations=bucket.conversations,
                calls=bucket.calls,
                cost=round(bucket.total_cost, 2),
                llm_cost=round(bucket.llm_cost, 2),
                avg_duration_sec=round(bucket.avg_duration, 1),
                success_rate=round(bucket.success_rate, 1),
                csat=round(bucket.csat, 2),
            )
        )
    return points


def _summary(
    session: Session,
    metrics: WindowMetrics,
    window: AnalyticsWindow,
    agent_id: str | None = None,
) -> AnalyticsSummary:
    current = metrics.current
    previous = metrics.previous
    live_agents = len(
        session.exec(select(Agent).where(Agent.status == "active")).all()
    )
    tests_statement = select(AgentTest)
    # These cards need counts, not tool payloads or full historical calls.
    tool_calls_statement = select(
        func.count(),
        func.count(case((ToolCall.status == "error", 1))),
    ).select_from(ToolCall).where(
        ToolCall.created_at >= _day_start(window.current_start),
        ToolCall.created_at < _day_start(window.end),
    )
    channels_statement = select(ChannelDeployment)
    campaigns_statement = select(OutboundCampaign)
    campaign_calls_statement = select(
        func.count(case((Call.status == "completed", 1))),
        func.count(case((col(Call.outcome).in_(sorted(MEETING_OUTCOMES)), 1))),
    ).select_from(Call).where(
        Call.summary.like(f"{CAMPAIGN_SUMMARY_PREFIX}%")  # type: ignore[attr-defined]
    )
    tools_statement = select(Tool)
    if agent_id:
        tests_statement = tests_statement.where(AgentTest.agent_id == agent_id)
        tool_calls_statement = tool_calls_statement.where(ToolCall.agent_id == agent_id)
        channels_statement = channels_statement.where(
            ChannelDeployment.agent_id == agent_id
        )
        campaigns_statement = campaigns_statement.where(
            OutboundCampaign.agent_id == agent_id
        )
        campaign_calls_statement = campaign_calls_statement.where(
            Call.agent_id == agent_id
        )
    tests = session.exec(tests_statement).all()
    tool_call_count, tool_errors = session.exec(tool_calls_statement).one()
    channels = session.exec(channels_statement).all()
    campaigns = session.exec(campaigns_statement).all()
    campaign_reached, campaign_meetings = session.exec(campaign_calls_statement).one()
    tools = session.exec(tools_statement).all()
    if agent_id:
        tools = [tool for tool in tools if agent_id in tool.agent_ids]
    active_sessions_statement = select(func.count()).select_from(RuntimeSession).where(
        RuntimeSession.status == "active", col(RuntimeSession.preview).is_(False)
    )
    if agent_id is not None:
        active_sessions_statement = active_sessions_statement.where(
            RuntimeSession.agent_id == agent_id
        )
    active_sessions = session.exec(active_sessions_statement).one()
    scored_tests = [test for test in tests if test.runs > 0]
    avg_pass_rate = (
        round(sum(test.pass_rate for test in scored_tests) / len(scored_tests), 1)
        if scored_tests
        else 0
    )

    return AnalyticsSummary(
        conversations=current.conversations,
        conversations_change=_change(current.conversations, previous.conversations),
        success_rate=round(current.success_rate, 1),
        success_change=round(current.success_rate - previous.success_rate, 1),
        avg_duration_sec=round(current.avg_duration, 1),
        duration_change=_change(current.avg_duration, previous.avg_duration),
        total_cost=round(current.total_cost, 2),
        cost_change=_change(current.total_cost, previous.total_cost),
        avg_cost=round(current.avg_cost, 3),
        avg_cost_change=_change(current.avg_cost, previous.avg_cost),
        llm_cost=round(current.llm_cost, 2),
        llm_cost_change=_change(current.llm_cost, previous.llm_cost),
        avg_llm_cost=round(current.avg_llm_cost, 3),
        avg_llm_cost_change=_change(current.avg_llm_cost, previous.avg_llm_cost),
        csat=round(current.csat, 2),
        csat_change=round(current.csat - previous.csat, 2),
        calls=current.calls,
        connected_calls=current.connected_calls,
        connect_rate=(
            round(current.connected_calls / current.calls * 100, 1)
            if current.calls
            else 0
        ),
        calls_cost=round(current.calls_cost, 2),
        active_conversations=active_sessions,
        live_agents=live_agents,
        tests=len(tests),
        test_pass_rate=avg_pass_rate,
        tools=len(tools),
        tool_error_rate=(
            round(tool_errors / tool_call_count * 100, 1) if tool_call_count else 0
        ),
        channels=len(channels),
        channel_conversations_24h=sum(
            channel.conversations_24h for channel in channels
        ),
        campaigns_active=sum(
            1 for campaign in campaigns if campaign.status == "running"
        ),
        campaign_reached=campaign_reached,
        campaign_meetings=campaign_meetings,
    )


def _workspace_stats(
    metrics: WindowMetrics, series: list[AnalyticsPoint]
) -> list[AnalyticsStat]:
    current = metrics.current
    previous = metrics.previous
    return [
        AnalyticsStat(
            key="conversations",
            label="Conversations",
            value=current.conversations,
            kind="count",
            delta=_change(current.conversations, previous.conversations),
            positive=current.conversations >= previous.conversations,
            history=[point.conversations for point in series],
        ),
        AnalyticsStat(
            key="avg_duration",
            label="Average duration",
            value=round(current.avg_duration, 1),
            kind="seconds",
            delta=_change(current.avg_duration, previous.avg_duration),
            positive=current.avg_duration <= previous.avg_duration,
            history=[point.avg_duration_sec for point in series],
        ),
        AnalyticsStat(
            key="total_cost",
            label="Total cost",
            value=round(current.total_cost, 2),
            kind="currency",
            delta=_change(current.total_cost, previous.total_cost),
            positive=current.total_cost <= previous.total_cost,
            history=[point.cost for point in series],
        ),
        AnalyticsStat(
            key="avg_cost",
            label="Average cost",
            value=round(current.avg_cost, 3),
            kind="currency",
            delta=_change(current.avg_cost, previous.avg_cost),
            positive=current.avg_cost <= previous.avg_cost,
            history=[
                round(point.cost / point.conversations, 3) if point.conversations else 0
                for point in series
            ],
        ),
        AnalyticsStat(
            key="llm_cost",
            label="Total LLM cost",
            value=round(current.llm_cost, 2),
            kind="currency",
            delta=_change(current.llm_cost, previous.llm_cost),
            positive=current.llm_cost <= previous.llm_cost,
            history=[point.llm_cost for point in series],
        ),
        AnalyticsStat(
            key="avg_llm_cost",
            label="Average LLM cost",
            value=round(current.avg_llm_cost, 3),
            kind="currency",
            delta=_change(current.avg_llm_cost, previous.avg_llm_cost),
            positive=current.avg_llm_cost <= previous.avg_llm_cost,
            history=[
                round(point.llm_cost / point.conversations, 3)
                if point.conversations
                else 0
                for point in series
            ],
        ),
    ]


def _agent_stats(metrics: WindowMetrics, series: list[AnalyticsPoint]) -> list[AnalyticsStat]:
    current = metrics.current
    previous = metrics.previous
    return [
        AnalyticsStat(
            key="conversations",
            label="Conversations",
            value=current.conversations,
            kind="count",
            delta=_change(current.conversations, previous.conversations),
            positive=current.conversations >= previous.conversations,
            history=[point.conversations for point in series],
        ),
        AnalyticsStat(
            key="success_rate",
            label="Success rate",
            value=round(current.success_rate, 1),
            kind="percent",
            delta=round(current.success_rate - previous.success_rate, 1),
            positive=current.success_rate >= previous.success_rate,
            history=[point.success_rate for point in series],
        ),
        AnalyticsStat(
            key="avg_duration",
            label="Avg. duration",
            value=round(current.avg_duration, 1),
            kind="seconds",
            delta=_change(current.avg_duration, previous.avg_duration),
            positive=current.avg_duration <= previous.avg_duration,
            history=[point.avg_duration_sec for point in series],
        ),
        AnalyticsStat(
            key="total_cost",
            label="Total cost",
            value=round(current.total_cost, 2),
            kind="currency",
            delta=_change(current.total_cost, previous.total_cost),
            positive=current.total_cost <= previous.total_cost,
            history=[point.cost for point in series],
        ),
        AnalyticsStat(
            key="avg_cost",
            label="Avg. cost",
            value=round(current.avg_cost, 3),
            kind="currency",
            delta=_change(current.avg_cost, previous.avg_cost),
            positive=current.avg_cost <= previous.avg_cost,
            history=[
                round(point.cost / point.conversations, 3) if point.conversations else 0
                for point in series
            ],
        ),
        AnalyticsStat(
            key="csat",
            label="CSAT",
            value=round(current.csat, 2),
            kind="rating",
            delta=round(current.csat - previous.csat, 2),
            positive=current.csat >= previous.csat,
            history=[point.csat for point in series],
        ),
    ]


def _sentiment(conversations: list[Conversation]) -> AnalyticsSentiment:
    if not conversations:
        return AnalyticsSentiment(positive=0, neutral=0, negative=0)
    total = len(conversations)
    positive = sum(1 for item in conversations if item.sentiment == "positive")
    neutral = sum(1 for item in conversations if item.sentiment == "neutral")
    negative = sum(1 for item in conversations if item.sentiment == "negative")
    return AnalyticsSentiment(
        positive=round(positive / total * 100),
        neutral=round(neutral / total * 100),
        negative=round(negative / total * 100),
    )


def _outcomes(conversations: list[Conversation]) -> list[AnalyticsOutcome]:
    counts: dict[str, int] = defaultdict(int)
    for conversation in conversations:
        counts[conversation.outcome] += 1
    ordered = [label for label in OUTCOME_ORDER if label in counts]
    ordered.extend(label for label in counts if label not in OUTCOME_ORDER)
    return [AnalyticsOutcome(label=label, value=counts[label]) for label in ordered]


def _topics(
    conversations: list[Conversation], previous: list[Conversation]
) -> list[AnalyticsTopic]:
    current_counts: dict[str, int] = defaultdict(int)
    previous_counts: dict[str, int] = defaultdict(int)
    for conversation in conversations:
        for tag in conversation.tags:
            if tag not in CHANNEL_TAGS and tag not in OUTCOME_TAGS:
                current_counts[tag] += 1
    for conversation in previous:
        for tag in conversation.tags:
            if tag not in CHANNEL_TAGS and tag not in OUTCOME_TAGS:
                previous_counts[tag] += 1
    topics = [
        AnalyticsTopic(
            label=TOPIC_LABELS.get(tag, tag.replace("-", " ").title()),
            count=count,
            change=count - previous_counts.get(tag, 0),
        )
        for tag, count in current_counts.items()
    ]
    topics.sort(key=lambda item: item.count, reverse=True)
    return topics[:6]


def _evaluations(conversations: list[Conversation], limit: int = 5) -> list[AnalyticsEvaluation]:
    return [
        AnalyticsEvaluation(
            id=conversation.id,
            user_name=conversation.user_name,
            agent_id=conversation.agent_id,
            agent_name=conversation.agent_name,
            outcome=conversation.outcome,
            sentiment=conversation.sentiment,
            summary=conversation.summary,
            score=conversation.score,
            started_at=conversation.started_at,
        )
        for conversation in [item for item in conversations if item.score > 0][:limit]
    ]


def _by_agent(
    session: Session, window: AnalyticsWindow, data: WindowRows
) -> list[AnalyticsAgentRead]:
    agents = session.exec(select(Agent)).all()
    conversations_by_agent: dict[str, list[Conversation]] = defaultdict(list)
    for conversation in data.current_conversations:
        conversations_by_agent[conversation.agent_id].append(conversation)
    rows: list[AnalyticsAgentRead] = []
    for agent in agents:
        metrics = _metrics(data, window, agent.id)
        trend = [
            metrics.current_days.get(
                window.current_start + timedelta(days=offset), Bucket()
            ).conversations
            for offset in range(window.days)
        ]
        rows.append(
            AnalyticsAgentRead(
                id=agent.id,
                name=agent.name,
                initials=agent.initials,
                color=agent.color,
                status=agent.status,
                conversations=metrics.current.conversations,
                success_rate=round(metrics.current.success_rate, 1),
                avg_duration_sec=round(metrics.current.avg_duration, 1),
                total_cost=round(metrics.current.total_cost, 2),
                avg_cost=round(metrics.current.avg_cost, 3),
                llm_cost=round(metrics.current.llm_cost, 2),
                csat=round(metrics.current.csat, 2),
                sentiment=_sentiment(conversations_by_agent.get(agent.id, [])),
                trend=trend,
            )
        )
    return rows


def workspace_analytics(session: Session, days: int = 7) -> WorkspaceAnalytics:
    window = AnalyticsWindow(_as_utc(utcnow()), days)
    data = _load_rows(session, window)
    metrics = _metrics(data, window)
    series = _series(metrics, window)
    summary = _summary(session, metrics, window)
    conversations = data.current_conversations
    return WorkspaceAnalytics(
        days=days,
        generated_at=window.generated_at,
        summary=summary,
        series=series,
        stats=_workspace_stats(metrics, series),
        by_agent=_by_agent(session, window, data),
        outcomes=_outcomes(conversations),
        sentiment=_sentiment(conversations),
        topics=_topics(conversations, data.previous_conversations),
        evaluations=_evaluations(conversations),
    )


def _cost_breakdown(current: Bucket) -> list[AnalyticsCostSlice]:
    """Return only observed spend categories, never estimated splits."""
    observed = [
        ("LLM inference", current.llm_cost),
        ("Telephony", current.calls_cost),
        ("Unclassified", max(0.0, current.cost - current.llm_cost)),
    ]
    slices = [(label, amount) for label, amount in observed if amount > 0]
    cost_total = sum(amount for _, amount in slices)
    if cost_total <= 0:
        return []
    return [
        AnalyticsCostSlice(
            label=label,
            value=round(amount / cost_total * 100, 1),
            amount=round(amount, 2),
        )
        for label, amount in slices
    ]


def agent_analytics(session: Session, agent_id: str, days: int = 7) -> AgentAnalytics:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise ValueError(f"Unknown agent id: {agent_id}")
    window = AnalyticsWindow(_as_utc(utcnow()), days)
    data = _load_rows(session, window, agent_id)
    metrics = _metrics(data, window, agent_id)
    series = _series(metrics, window)
    summary = _summary(session, metrics, window, agent_id)
    conversations = data.current_conversations
    return AgentAnalytics(
        days=days,
        generated_at=window.generated_at,
        agent_id=agent.id,
        agent_name=agent.name,
        status=agent.status,
        summary=summary,
        series=series,
        stats=_agent_stats(metrics, series),
        outcomes=_outcomes(conversations),
        sentiment=_sentiment(conversations),
        topics=_topics(conversations, data.previous_conversations),
        evaluations=_evaluations(conversations),
        cost_breakdown=_cost_breakdown(metrics.current),
        latency=AnalyticsLatency(
            stt_ms=0, llm_ms=0, tts_ms=0, total_ms=0, available=False
        ),
    )
