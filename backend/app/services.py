import re
from uuid import uuid4

from sqlalchemy import func
from sqlmodel import Session, select

from app.models import Agent, AgentVersion, Call
from app.schemas import AgentSetup

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")

CAMPAIGN_SUMMARY_PREFIX = "Outbound campaign ["
MEETING_OUTCOMES = frozenset(
    {"Booked", "Demo booked", "Qualified", "Meeting booked"}
)

SNAPSHOT_FIELDS = (
    "name",
    "description",
    "color",
    "status",
    "voice_id",
    "voice_name",
    "llm_provider",
    "llm_model",
    "language",
    "temperature",
    "tags",
    "first_message",
    "system_prompt",
    "setup",
)


def slugify(value: str) -> str:
    slug = _SLUG_STRIP.sub("-", value.lower()).strip("-")
    return slug[:64] or "agent"


def initials_for(name: str) -> str:
    words = [word for word in re.split(r"\s+", name.strip()) if word]
    if not words:
        return "AG"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[-1][0]).upper()


def default_metrics() -> dict:
    return {
        "conversations": 0,
        "conversations_change": 0,
        "success_rate": 0,
        "avg_duration_sec": 0,
        "total_cost": 0,
        "avg_cost": 0,
        "llm_cost": 0,
        "csat": 0,
    }


def default_setup(prompt: str = "", voice_id: str = "") -> dict:
    setup = AgentSetup(prompt=bool(prompt), voice=bool(voice_id))
    return setup.model_dump()


def unique_agent_id(session: Session, base: str) -> str:
    candidate = slugify(base)
    if session.get(Agent, candidate) is None:
        return candidate
    index = 2
    while True:
        suffix = f"-{index}"
        candidate = f"{slugify(base)[: 64 - len(suffix)]}{suffix}"
        if session.get(Agent, candidate) is None:
            return candidate
        index += 1


def unique_conversation_id() -> str:
    return f"conv_{uuid4().hex[:10]}"


def campaign_call_filter(campaign_id: str):
    """Match calls logged for a campaign by their summary marker."""
    return Call.summary.like(f"{CAMPAIGN_SUMMARY_PREFIX}{campaign_id}]%")  # type: ignore[attr-defined]


def campaign_call_metrics(
    session: Session, campaign_id: str
) -> tuple[int, int, float, int]:
    """Return (calls, connected, connect_rate, meetings) from real call rows."""
    calls = session.exec(select(Call).where(campaign_call_filter(campaign_id))).all()
    total = len(calls)
    connected = sum(1 for call in calls if call.status == "completed")
    meetings = sum(1 for call in calls if call.outcome in MEETING_OUTCOMES)
    connect_rate = round(connected / total * 100, 1) if total else 0.0
    return total, connected, connect_rate, meetings


def agent_snapshot(agent: Agent) -> dict:
    return {field: getattr(agent, field) for field in SNAPSHOT_FIELDS}


def record_agent_version(
    session: Session, agent: Agent, *, created_by: str = "", label: str = ""
) -> AgentVersion:
    latest = session.exec(
        select(func.max(AgentVersion.version)).where(AgentVersion.agent_id == agent.id)
    ).one()
    version = AgentVersion(
        id=f"ver_{uuid4().hex[:12]}",
        agent_id=agent.id,
        version=(latest or 0) + 1,
        label=label[:120],
        snapshot=agent_snapshot(agent),
        created_by=created_by,
    )
    session.add(version)
    session.commit()
    session.refresh(version)
    return version
