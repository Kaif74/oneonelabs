import json
import re
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
from sqlmodel import Session, select

from app.core.config import get_settings
from app.knowledge import search_knowledge
from app.models import Agent, Conversation, RuntimeSession, Tool, utcnow
from app.schemas import (
    KnowledgeSearchHit,
    RuntimeProvider,
    RuntimeReply,
    RuntimeSessionCreate,
    RuntimeSessionRead,
    RuntimeToolEvent,
    TranscriptItem,
)
from app.services import unique_conversation_id
from app.tools import execute_tool

TRANSFER_KEYWORDS = (
    "human",
    "representative",
    "real person",
    "speak to someone",
    "speak with someone",
    "transfer me",
    "front desk manager",
)
END_KEYWORDS = (
    "goodbye",
    "good bye",
    "bye",
    "that's all",
    "thats all",
    "end the call",
    "hang up",
)
GREETINGS = {"hi", "hello", "hey", "good morning", "good afternoon", "good evening"}
THANKS = {"thanks", "thank you", "thank you so much", "appreciate it"}
_WHITESPACE = re.compile(r"\s+")


class RuntimeSessionError(ValueError):
    """The runtime session cannot accept this operation."""


class RuntimeProviderError(RuntimeError):
    """The configured LLM provider failed."""


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def message_id(role: str) -> str:
    return f"{role[:1]}_{uuid4().hex[:10]}"


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60}:{total % 60:02d}"


def truncate(text: str, limit: int) -> str:
    cleaned = _WHITESPACE.sub(" ", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0]
    return f"{cut}…"


def stream_chunks(text: str, size: int = 28) -> list[str]:
    words = text.split()
    chunks: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > size:
            chunks.append(f"{current} ")
            current = word
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [text]


def _transcript_item(
    role: str,
    text: str,
    elapsed: float,
    *,
    tool_name: str | None = None,
    tool_status: str | None = None,
    latency_ms: int | None = None,
) -> dict[str, Any]:
    return TranscriptItem(
        id=message_id(role),
        role=role,
        text=text[:8000],
        time=format_elapsed(elapsed),
        tool_name=tool_name,
        tool_status=tool_status,
        latency_ms=latency_ms,
    ).model_dump()


def start_session(
    session: Session, agent: Agent, payload: RuntimeSessionCreate
) -> tuple[RuntimeSession, Conversation]:
    if agent.status == "paused" and not payload.preview:
        raise RuntimeSessionError(
            "Agent is paused. Start a preview session or activate the agent first."
        )

    now = utcnow()
    conversation_id = unique_conversation_id()
    transcript: list[dict[str, Any]] = []
    if agent.first_message.strip():
        transcript.append(_transcript_item("agent", agent.first_message, 0))

    conversation = Conversation(
        id=conversation_id,
        agent_id=agent.id,
        agent_name=agent.name,
        user_name=payload.user_name,
        user_email=payload.user_email,
        channel=payload.channel,
        outcome="In progress",
        sentiment="neutral",
        duration_sec=0,
        cost=0,
        llm_cost=0,
        started_at=now,
        summary="",
        tags=["runtime", "preview" if payload.preview else payload.channel.lower()],
        score=0,
        transcript=transcript,
        evaluation={"task_completion": 0, "tone": 0, "accuracy": 0},
    )
    runtime = RuntimeSession(
        id=f"rt_{uuid4().hex[:10]}",
        agent_id=agent.id,
        conversation_id=conversation_id,
        channel=payload.channel,
        status="active",
        preview=payload.preview,
        user_name=payload.user_name,
        user_email=payload.user_email,
        turn_count=0,
        created_at=now,
        updated_at=now,
    )
    session.add(conversation)
    session.add(runtime)
    session.commit()
    session.refresh(conversation)
    session.refresh(runtime)
    return runtime, conversation


def session_payload(session: Session, runtime: RuntimeSession, agent: Agent) -> RuntimeSessionRead:
    conversation = session.get(Conversation, runtime.conversation_id)
    transcript = conversation.transcript if conversation else []
    return RuntimeSessionRead(
        id=runtime.id,
        agent_id=runtime.agent_id,
        agent_name=agent.name,
        conversation_id=runtime.conversation_id,
        channel=runtime.channel,
        status=runtime.status,
        preview=runtime.preview,
        user_name=runtime.user_name,
        user_email=runtime.user_email,
        turn_count=runtime.turn_count,
        created_at=runtime.created_at,
        updated_at=runtime.updated_at,
        ended_at=runtime.ended_at,
        transcript=transcript,
    )


def _find_tool(session: Session, agent_id: str, name: str) -> Tool | None:
    tool = session.exec(select(Tool).where(Tool.name == name)).first()
    if tool is None or tool.status == "disabled":
        return None
    if tool.agent_ids and agent_id not in tool.agent_ids:
        return None
    return tool


def _run_tool(
    session: Session,
    tool: Tool,
    agent: Agent,
    conversation: Conversation,
    arguments: dict[str, Any],
    elapsed: float,
) -> tuple[RuntimeToolEvent, dict[str, Any]]:
    call = execute_tool(
        session,
        tool,
        arguments,
        agent_id=agent.id,
        conversation_id=conversation.id,
    )
    event = RuntimeToolEvent(
        call_id=call.id or 0,
        tool_id=tool.id,
        name=tool.name,
        status=call.status,
        latency_ms=call.latency_ms,
        result=call.response_json,
        error=call.error,
    )
    if call.response_json is not None:
        tool_text = json.dumps(call.response_json)
    else:
        tool_text = call.error or call.response_body or f"{tool.name} completed"
    item = _transcript_item(
        "tool",
        tool_text,
        elapsed,
        tool_name=tool.name,
        tool_status=call.status,
        latency_ms=round(call.latency_ms),
    )
    return event, item


def _citation_reply(citations: list[KnowledgeSearchHit]) -> str:
    top = citations[0]
    snippet = truncate(top.text, 420)
    reply = f"Here's what I found in {top.document_name}: {snippet}"
    if len(citations) > 1:
        others = ", ".join(hit.document_name for hit in citations[1:2])
        reply += f" I also found related details in {others}."
    return reply


def _local_reply(
    session: Session,
    agent: Agent,
    conversation: Conversation,
    text: str,
    citations: list[KnowledgeSearchHit],
    elapsed: float,
) -> tuple[str, list[RuntimeToolEvent], list[dict[str, Any]]]:
    lowered = text.lower().strip().rstrip("!.")
    events: list[RuntimeToolEvent] = []
    tool_items: list[dict[str, Any]] = []

    if lowered in GREETINGS or lowered.split(" ")[0] in {"hi", "hello", "hey"}:
        return f"Hello! I'm {agent.name}. How can I help you today?", events, tool_items

    if lowered in THANKS:
        return "You're very welcome. Is there anything else I can help with?", events, tool_items

    if any(keyword in lowered for keyword in TRANSFER_KEYWORDS):
        tool = _find_tool(session, agent.id, "transfer_to_human")
        if tool is not None:
            event, item = _run_tool(
                session,
                tool,
                agent,
                conversation,
                {"department": "human teammate"},
                elapsed,
            )
            events.append(event)
            tool_items.append(item)
            return (
                "Of course — I'm connecting you with a human teammate now. One moment, please.",
                events,
                tool_items,
            )
        return (
            "I can ask a teammate to follow up with you. Would you like me to arrange that?",
            events,
            tool_items,
        )

    if any(keyword in lowered for keyword in END_KEYWORDS):
        tool = _find_tool(session, agent.id, "end_call")
        if tool is not None:
            event, item = _run_tool(
                session,
                tool,
                agent,
                conversation,
                {"reason": "caller finished"},
                elapsed,
            )
            events.append(event)
            tool_items.append(item)
            return "Thanks for calling. Have a great day — goodbye!", events, tool_items
        return "Thanks for calling. Goodbye!", events, tool_items

    if citations:
        return _citation_reply(citations), events, tool_items

    return (
        "I couldn't find that in the knowledge base yet. I can connect you with a "
        "teammate who can help, or you can ask me something else.",
        events,
        tool_items,
    )


def _provider_reply(
    agent: Agent,
    transcript: list[dict[str, Any]],
    citations: list[KnowledgeSearchHit],
) -> str:
    settings = get_settings()
    system_prompt = agent.system_prompt.strip() or (
        f"You are {agent.name}, a helpful voice assistant. Keep replies concise and spoken."
    )
    if citations:
        context = "\n\n".join(
            f"[{index}] {hit.document_name}: {truncate(hit.text, 600)}"
            for index, hit in enumerate(citations, start=1)
        )
        system_prompt += (
            "\n\nKnowledge base context. Use it when relevant and cite sources as [1], "
            f"[2], and so on:\n{context}"
        )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for item in transcript[-12:]:
        if item.get("role") == "user":
            messages.append({"role": "user", "content": item["text"]})
        elif item.get("role") == "agent":
            messages.append({"role": "assistant", "content": item["text"]})

    payload = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": agent.temperature,
        "max_tokens": settings.llm_max_tokens,
    }
    headers = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"

    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    try:
        with httpx.Client(timeout=settings.llm_timeout_seconds) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
        content = data["choices"][0]["message"]["content"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise RuntimeProviderError(f"LLM provider request failed: {exc}") from exc

    if not isinstance(content, str) or not content.strip():
        raise RuntimeProviderError("LLM provider returned an empty reply")
    return content.strip()


def process_message(
    session: Session,
    runtime: RuntimeSession,
    agent: Agent,
    text: str,
) -> RuntimeReply:
    if runtime.status != "active":
        raise RuntimeSessionError("This session has ended")

    conversation = session.get(Conversation, runtime.conversation_id)
    if conversation is None:
        raise RuntimeSessionError("Conversation for this session is missing")

    started = time.perf_counter()
    now = utcnow()
    elapsed = (now - as_utc(runtime.created_at)).total_seconds()
    transcript = [dict(item) for item in conversation.transcript]
    user_item = _transcript_item("user", text, elapsed)
    transcript.append(user_item)

    citations = search_knowledge(session, text, agent_id=agent.id, top_k=3).results

    settings = get_settings()
    provider: RuntimeProvider = "local"
    provider_error: str | None = None
    reply_text: str | None = None
    tool_events: list[RuntimeToolEvent] = []
    tool_items: list[dict[str, Any]] = []

    if settings.llm_configured:
        provider = "openai-compatible"
        try:
            reply_text = _provider_reply(agent, transcript, citations)
        except RuntimeProviderError as exc:
            provider = "local"
            provider_error = str(exc)

    if reply_text is None:
        reply_text, tool_events, tool_items = _local_reply(
            session,
            agent,
            conversation,
            text,
            citations,
            elapsed,
        )

    transcript.extend(tool_items)
    assistant_item = _transcript_item("agent", reply_text, elapsed)
    transcript.append(assistant_item)

    finished = utcnow()
    conversation.transcript = transcript
    conversation.duration_sec = int((finished - as_utc(runtime.created_at)).total_seconds())
    conversation.summary = _running_summary(transcript)
    runtime.turn_count += 1
    runtime.updated_at = finished

    if any(event.name == "end_call" and event.status == "success" for event in tool_events):
        conversation.outcome = "Resolved"
        runtime.status = "ended"
        runtime.ended_at = finished
    else:
        conversation.outcome = "In progress"

    session.add(conversation)
    session.add(runtime)
    session.commit()
    session.refresh(conversation)
    session.refresh(runtime)

    return RuntimeReply(
        session_id=runtime.id,
        message=TranscriptItem(**assistant_item),
        citations=citations,
        tool_calls=tool_events,
        provider=provider,
        provider_error=provider_error,
        took_ms=round((time.perf_counter() - started) * 1000, 2),
        session_status=runtime.status,
    )


def _running_summary(transcript: list[dict[str, Any]]) -> str:
    user_text = next((item["text"] for item in transcript if item.get("role") == "user"), "")
    assistant_text = next(
        (item["text"] for item in reversed(transcript) if item.get("role") == "agent"),
        "",
    )
    parts = []
    if user_text:
        parts.append(f"Customer: {truncate(user_text, 160)}")
    if assistant_text:
        parts.append(f"Agent: {truncate(assistant_text, 220)}")
    return " ".join(parts)[:400]


def end_session(
    session: Session,
    runtime: RuntimeSession,
    *,
    outcome: str | None = None,
) -> None:
    if runtime.status == "ended":
        return

    now = utcnow()
    conversation = session.get(Conversation, runtime.conversation_id)
    duration = int((now - as_utc(runtime.created_at)).total_seconds())
    if conversation is not None:
        conversation.duration_sec = duration
        if runtime.turn_count:
            conversation.summary = _running_summary(conversation.transcript) or "Session ended."
        else:
            conversation.summary = "Session ended."
        if outcome is not None:
            conversation.outcome = outcome
        elif conversation.outcome == "In progress":
            conversation.outcome = "Resolved" if runtime.turn_count else "Abandoned"
        session.add(conversation)

    runtime.status = "ended"
    runtime.ended_at = now
    runtime.updated_at = now
    session.add(runtime)
    session.commit()
    session.refresh(runtime)
    if conversation is not None:
        session.refresh(conversation)
        from app.webhooks import emit_event

        emit_event(
            session,
            "conversation.ended",
            {
                "conversation_id": conversation.id,
                "agent_id": conversation.agent_id,
                "agent_name": conversation.agent_name,
                "channel": conversation.channel,
                "outcome": conversation.outcome,
                "sentiment": conversation.sentiment,
                "duration_sec": conversation.duration_sec,
                "summary": conversation.summary,
            },
        )


def resolve_agent(session: Session, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise LookupError(f"Agent '{agent_id}' not found")
    return agent


def resolve_runtime(session: Session, session_id: str) -> RuntimeSession:
    runtime = session.get(RuntimeSession, session_id)
    if runtime is None:
        raise LookupError(f"Runtime session '{session_id}' not found")
    return runtime
