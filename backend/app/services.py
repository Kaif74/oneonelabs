import re

from sqlmodel import Session

from app.models import Agent
from app.schemas import AgentSetup

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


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
    from uuid import uuid4

    return f"conv_{uuid4().hex[:10]}"
