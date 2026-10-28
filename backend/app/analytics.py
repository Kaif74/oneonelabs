from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlmodel import Session, select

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
COST_COLORS = ["#18181b", "#5b8cff", "#7cc4a4", "#f0b35b", "#d9d8d3"]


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
    current_days: dict[str, Bucket] = field(default_factory=dict)
    previous_days: dict[str, Bucket] = field(default_factory=dict)


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def _parse_day(value: str) -> date:
    return date.fromisoformat(value)


def _change(current: float, previous: float) -> float:
    if previous == 0:
        return 0.0
    return round((current - previous) / previous * 100, 1)


def _day_label(day: date) -> str:
    return day.strftime("%a")


def _window(days: int) -> tuple[date, date]:
    today = utcnow().date()
    return today - timedelta(days=days - 1), today


def _snapshot_buckets(
    session: Session,
    start: date,
    end: date,
    agent_id: str | None = None,
) -> dict[str, Bucket]:
    statement = select(AnalyticsDaily).where(
        AnalyticsDaily.day >= start.isoformat(),
        AnalyticsDaily.day <= end.isoformat(),
    )
    if agent_id:
        statement = statement.where(AnalyticsDaily.agent_id == agent_id)
    buckets: dict[str, Bucket] = {}
    for row in session.exec(statement).all():
        bucket = buckets.setdefault(row.day, Bucket())
        bucket.conversations += row.conversations
        bucket.successful += row.successful
        bucket.duration_sum += row.avg_duration_sec * row.conversations
        bucket.cost += row.cost
        bucket.llm_cost += row.llm_cost
        bucket.csat_weight += row.csat * row.conversations
        bucket.csat_count += row.conversations
    return buckets


def _live_buckets(
    session: Session,
    start: datetime,
    end: datetime,
    agent_id: str | None = None,
) -> dict[str, Bucket]:
    statement = select(Conversation).where(
        Conversation.started_at >= start,
        Conversation.started_at < end,
    )
    if agent_id:
        statement = statement.where(Conversation.agent_id == agent_id)
    buckets: dict[str, Bucket] = {}
    for conversation in session.exec(statement).all():
        if "preview" in conversation.tags:
            continue
        day = conversation.started_at.date().isoformat()
        bucket = buckets.setdefault(day, Bucket())
        bucket.conversations += 1
        if conversation.outcome in SUCCESS_OUTCOMES:
            bucket.successful += 1
        bucket.duration_sum += conversation.duration_sec
        bucket.cost += conversation.cost
        bucket.llm_cost += conversation.llm_cost
        if conversation.score > 0:
            bucket.csat_weight += conversation.score / 20
            bucket.csat_count += 1
    return buckets


def _call_buckets(
    session: Session,
    start: datetime,
    end: datetime,
    agent_id: str | None = None,
) -> dict[str, Bucket]:
    statement = select(Call).where(Call.started_at >= start, Call.started_at < end)
    if agent_id:
        statement = statement.where(Call.agent_id == agent_id)
    buckets: dict[str, Bucket] = {}
    for call in session.exec(statement).all():
        day = call.started_at.date().isoformat()
        bucket = buckets.setdefault(day, Bucket())
        bucket.calls += 1
        if call.status == "completed":
            bucket.connected_calls += 1
        if not call.conversation_id:
            bucket.calls_cost += call.cost
    return buckets


def _merge(target: dict[str, Bucket], source: dict[str, Bucket]) -> None:
    for day, bucket in source.items():
        target.setdefault(day, Bucket()).add(bucket)


def _sum(buckets: dict[str, Bucket]) -> Bucket:
    total = Bucket()
    for bucket in buckets.values():
        total.add(bucket)
    return total


def _load_window(
    session: Session,
    days: int,
    agent_id: str | None = None,
) -> WindowMetrics:
    start, end = _window(days)
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)

    current = _snapshot_buckets(session, start, end, agent_id)
    previous = _snapshot_buckets(session, previous_start, previous_end, agent_id)

    # Snapshots cover completed days. Today's live conversations and all calls
    # inside each window are added on top.
    today = end
    live_start = _day_start(today)
    live_end = live_start + timedelta(days=1)
    _merge(current, _live_buckets(session, live_start, live_end, agent_id))
    _merge(
        current,
        _call_buckets(
            session,
            _day_start(start),
            _day_start(end) + timedelta(days=1),
            agent_id,
        ),
    )
    _merge(
        previous,
        _live_buckets(
            session,
            _day_start(previous_start),
            _day_start(previous_end) + timedelta(days=1),
            agent_id,
        ),
    )
    _merge(
        previous,
        _call_buckets(
            session,
            _day_start(previous_start),
            _day_start(previous_end) + timedelta(days=1),
            agent_id,
        ),
    )

    return WindowMetrics(
        current=_sum(current),
        previous=_sum(previous),
        current_days=current,
        previous_days=previous,
    )


def _series(metrics: WindowMetrics, days: int) -> list[AnalyticsPoint]:
    start, _ = _window(days)
    points: list[AnalyticsPoint] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        key = day.isoformat()
        bucket = metrics.current_days.get(key, Bucket())
        points.append(
            AnalyticsPoint(
                date=key,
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
    days: int,
    agent_id: str | None = None,
) -> AnalyticsSummary:
    current = metrics.current
    previous = metrics.previous
    live_agents = len(
        session.exec(select(Agent).where(Agent.status == "active")).all()
    )
    tests_statement = select(AgentTest)
    tool_calls_statement = select(ToolCall).where(
        ToolCall.created_at >= _day_start(_window(days)[0])
    )
    channels_statement = select(ChannelDeployment)
    campaigns_statement = select(OutboundCampaign)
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
    tests = session.exec(tests_statement).all()
    tool_calls = session.exec(tool_calls_statement).all()
    tool_errors = sum(1 for call in tool_calls if call.status == "error")
    channels = session.exec(channels_statement).all()
    campaigns = session.exec(campaigns_statement).all()
    tools = session.exec(tools_statement).all()
    if agent_id:
        tools = [tool for tool in tools if agent_id in tool.agent_ids]
    active_sessions = session.exec(
        select(RuntimeSession).where(RuntimeSession.status == "active")
    ).all()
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
        active_conversations=len(active_sessions),
        live_agents=live_agents,
        tests=len(tests),
        test_pass_rate=avg_pass_rate,
        tools=len(tools),
        tool_error_rate=(
            round(tool_errors / len(tool_calls) * 100, 1) if tool_calls else 0
        ),
        channels=len(channels),
        channel_conversations_24h=sum(
            channel.conversations_24h for channel in channels
        ),
        campaigns_active=sum(
            1 for campaign in campaigns if campaign.status == "running"
        ),
        campaign_reached=sum(campaign.connected for campaign in campaigns),
        campaign_meetings=sum(campaign.meetings_booked for campaign in campaigns),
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


def _conversations_between(
    session: Session,
    start_day: date,
    end_day: date,
    agent_id: str | None = None,
) -> list[Conversation]:
    statement = select(Conversation).where(
        Conversation.started_at >= _day_start(start_day),
        Conversation.started_at < _day_start(end_day) + timedelta(days=1),
    )
    if agent_id:
        statement = statement.where(Conversation.agent_id == agent_id)
    conversations = [
        conversation
        for conversation in session.exec(statement).all()
        if "preview" not in conversation.tags
    ]
    return sorted(conversations, key=lambda item: item.started_at, reverse=True)


def _conversations_in_window(
    session: Session, days: int, agent_id: str | None = None
) -> list[Conversation]:
    start, end = _window(days)
    return _conversations_between(session, start, end, agent_id)


def _previous_conversations(
    session: Session, days: int, agent_id: str | None = None
) -> list[Conversation]:
    start, _ = _window(days)
    end = start - timedelta(days=1)
    return _conversations_between(
        session, end - timedelta(days=days - 1), end, agent_id
    )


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


def _outcomes(
    conversations: list[Conversation], total: int | None = None
) -> list[AnalyticsOutcome]:
    counts: dict[str, int] = defaultdict(int)
    for conversation in conversations:
        counts[conversation.outcome] += 1
    ordered = [label for label in OUTCOME_ORDER if label in counts]
    ordered.extend(label for label in counts if label not in OUTCOME_ORDER)
    if not counts:
        return []
    observed = sum(counts.values())
    target = total if total and total > 0 else observed
    if target != observed:
        scaled = {
            label: max(0, round(counts[label] / observed * target))
            for label in ordered
        }
        drift = target - sum(scaled.values())
        if scaled:
            largest = max(scaled, key=scaled.get)
            scaled[largest] = max(0, scaled[largest] + drift)
        counts = defaultdict(int, scaled)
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


def _by_agent(session: Session, days: int) -> list[AnalyticsAgentRead]:
    agents = session.exec(select(Agent)).all()
    rows: list[AnalyticsAgentRead] = []
    for agent in agents:
        metrics = _load_window(session, days, agent.id)
        conversations = _conversations_in_window(session, days, agent.id)
        start, _ = _window(days)
        trend = [
            metrics.current_days.get(
                (start + timedelta(days=offset)).isoformat(), Bucket()
            ).conversations
            for offset in range(days)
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
                sentiment=_sentiment(conversations),
                trend=trend,
            )
        )
    return rows


def workspace_analytics(session: Session, days: int = 7) -> WorkspaceAnalytics:
    metrics = _load_window(session, days)
    series = _series(metrics, days)
    summary = _summary(session, metrics, days)
    conversations = _conversations_in_window(session, days)
    previous = _previous_conversations(session, days)
    return WorkspaceAnalytics(
        days=days,
        generated_at=utcnow(),
        summary=summary,
        series=series,
        stats=_workspace_stats(metrics, series),
        by_agent=_by_agent(session, days),
        outcomes=_outcomes(conversations, summary.conversations),
        sentiment=_sentiment(conversations),
        topics=_topics(conversations, previous),
        evaluations=_evaluations(conversations),
    )


def agent_analytics(session: Session, agent_id: str, days: int = 7) -> AgentAnalytics:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise ValueError(f"Unknown agent id: {agent_id}")
    metrics = _load_window(session, days, agent_id)
    series = _series(metrics, days)
    summary = _summary(session, metrics, days, agent_id)
    conversations = _conversations_in_window(session, days, agent_id)
    previous = _previous_conversations(session, days, agent_id)
    current = metrics.current
    total = current.total_cost
    llm = current.llm_cost
    telephony = current.calls_cost
    remaining = max(0.0, total - llm - telephony)
    slices = [
        ("LLM inference", llm, COST_COLORS[0]),
        ("Speech to text", remaining * 0.42, COST_COLORS[1]),
        ("Text to speech", remaining * 0.37, COST_COLORS[2]),
        ("Telephony", telephony, COST_COLORS[3]),
        ("Platform", remaining * 0.21, COST_COLORS[4]),
    ]
    cost_total = sum(amount for _, amount, _ in slices) or 1
    cost_breakdown = [
        AnalyticsCostSlice(
            label=label,
            value=round(amount / cost_total * 100, 1),
            amount=round(amount, 2),
        )
        for label, amount, _ in slices
    ]
    return AgentAnalytics(
        days=days,
        generated_at=utcnow(),
        agent_id=agent.id,
        agent_name=agent.name,
        status=agent.status,
        summary=summary,
        series=series,
        stats=_agent_stats(metrics, series),
        outcomes=_outcomes(conversations, summary.conversations),
        sentiment=_sentiment(conversations),
        topics=_topics(conversations, previous),
        evaluations=_evaluations(conversations),
        cost_breakdown=cost_breakdown,
        latency=AnalyticsLatency(
            stt_ms=180, llm_ms=410, tts_ms=90, total_ms=680
        ),
    )
