import atexit
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import uuid4

import httpx
from sqlmodel import Session, select

from app.core.config import get_settings
from app.evaluation_policy import evaluation_policy
from app.execution_config import current_config, execution_config
from app.guardrails import evaluate_guardrails
from app.knowledge import search_knowledge
from app.limits import runtime_turn_lock
from app.model_labels import preview_model_label
from app.models import (
    Agent,
    Conversation,
    EndUser,
    Guardrail,
    KnowledgeIndexVersion,
    Procedure,
    RuntimeSession,
    Tool,
    utcnow,
)
from app.provider_network import AsyncPublicProviderTransport, PublicProviderTransport
from app.schemas import (
    KnowledgeSearchHit,
    RuntimeProvider,
    RuntimeReply,
    RuntimeSessionCreate,
    RuntimeSessionRead,
    RuntimeToolEvent,
    TranscriptItem,
)
from app.security import decrypt_secret
from app.services import unique_conversation_id
from app.speech_text import VOICE_REPLY_INSTRUCTION
from app.tools import (
    ToolArgumentError,
    ToolConfigError,
    execute_tool,
    preview_end_call_parameters,
    run_preview_end_call,
)
from app.workflow_engine import (
    advance_state,
    initial_state,
    load_workflow,
    prepare_turn,
    workflow_closing_guidance,
    workflow_prompt,
)

_WHITESPACE = re.compile(r"\s+")
_MAX_TOOL_ROUNDS = 4

logger = logging.getLogger("oneone.runtime")
_installation_client: httpx.Client | None = None
_llm_clients_lock = threading.Lock()
# Voice turns run the HTTP request on their transport loop so barge-in can cancel it.
voice_llm_request: ContextVar[Callable | None] = ContextVar("voice_llm_request", default=None)


def _installation_llm_client() -> httpx.Client:
    """Reuse installation LLM connections, keyed by the client's normal TLS origin."""
    global _installation_client
    with _llm_clients_lock:
        if _installation_client is None or _installation_client.is_closed:
            _installation_client = httpx.Client(follow_redirects=False, trust_env=False)
        return _installation_client


@atexit.register
def clear_llm_clients() -> None:
    """Close the shared installation client."""
    global _installation_client
    with _llm_clients_lock:
        if _installation_client is not None:
            _installation_client.close()
            _installation_client = None


class RuntimeSessionError(ValueError):
    """The runtime session cannot accept this operation."""


class RuntimeProviderError(RuntimeError):
    """The configured LLM provider failed or is missing."""


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def message_id(role: str) -> str:
    return f"{role[:1]}_{uuid4().hex}"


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
    guardrail_action: str | None = None,
    latency_ms: int | None = None,
) -> dict[str, Any]:
    return TranscriptItem(
        id=message_id(role),
        role=role,
        text=text[:8000],
        time=format_elapsed(elapsed),
        tool_name=tool_name,
        tool_status=tool_status,
        guardrail_action=guardrail_action,
        latency_ms=latency_ms,
    ).model_dump()


def _agent_guardrails(session: Session, agent_id: str) -> list[Guardrail]:
    config = current_config.get()
    if config is not None:
        return [Guardrail(**item) for item in config.get("guardrails", [])]
    return list(
        session.exec(
            select(Guardrail)
            .where(Guardrail.agent_id == agent_id, Guardrail.enabled.is_(True))
            .order_by(Guardrail.created_at, Guardrail.id)
        ).all()
    )


def _agent_procedures(session: Session, agent_id: str) -> list[Procedure]:
    config = current_config.get()
    if config is not None:
        return [Procedure(**item) for item in config.get("procedures", [])]
    return list(
        session.exec(
            select(Procedure)
            .where(Procedure.agent_id == agent_id, Procedure.enabled.is_(True))
            .order_by(Procedure.position, Procedure.created_at, Procedure.id)
        ).all()
    )


def _procedures_prompt(procedures: list[Procedure]) -> str:
    if not procedures:
        return ""
    lines = ["Follow these procedures when they apply, in order:"]
    for index, procedure in enumerate(procedures[:8], start=1):
        parts = [f"{index}. {procedure.name}"]
        if procedure.trigger.strip():
            parts.append(f"Trigger: {truncate(procedure.trigger, 160)}")
        if procedure.description.strip():
            parts.append(truncate(procedure.description, 400))
        if procedure.steps:
            steps = "; ".join(truncate(step, 240) for step in procedure.steps[:12])
            parts.append(f"Steps: {steps}")
        lines.append(" - ".join(parts))
    return "\n".join(lines)[:4000]


def _guardrail_item(event: dict[str, Any], elapsed: float) -> dict[str, Any]:
    return _transcript_item(
        "tool",
        event["detail"],
        elapsed,
        tool_name=f"guardrail:{event['name']}",
        guardrail_action=event["action"],
    )


def _finalize_turn(
    session: Session,
    runtime: RuntimeSession,
    conversation: Conversation,
    transcript: list[dict[str, Any]],
    finished: datetime,
    *,
    terminal: bool,
) -> None:
    fence = session.info.get("voice_fence")
    if fence is not None:
        fence.check_commit(session, runtime)
    conversation.transcript = transcript
    conversation.duration_sec = int((finished - as_utc(runtime.created_at)).total_seconds())
    conversation.summary = _running_summary(transcript)
    runtime.turn_count += 1
    runtime.updated_at = finished
    if terminal:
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


def _upsert_end_user(session: Session, payload: RuntimeSessionCreate) -> EndUser | None:
    if payload.preview:
        return None
    email = payload.user_email.strip().lower()
    name = payload.user_name.strip() or "Anonymous"
    if not email and name == "Anonymous":
        return None
    user = session.exec(select(EndUser).where(EndUser.email == email)).first() if email else None
    now = utcnow()
    if user is None:
        user = EndUser(
            id=f"eu_{uuid4().hex}",
            name=name,
            email=email,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(user)
    else:
        user.name = name or user.name
        user.last_seen_at = now
        user.updated_at = now
        session.add(user)
    session.flush()
    return user


def start_session(
    session: Session,
    agent: Agent,
    payload: RuntimeSessionCreate,
    *,
    channel_id: str | None = None,
    commit: bool = True,
) -> tuple[RuntimeSession, Conversation]:
    # Admission is evaluated once, at the moment a new session is created. Later
    # turns, reconnects and worker replacement continue the already-admitted
    # session and deliberately do not call this, so expiry never terminates an
    # active call.
    from app.licensing.admission import record_admission, require_admission

    admission = require_admission(session, action="Start a new AI session")

    if agent.status == "paused" and not payload.preview:
        raise RuntimeSessionError(
            "Agent is paused. Start a preview session or activate the agent first."
        )

    from app.publication import AgentPublication, AgentRelease, capture_config

    release = None
    if payload.release_id:
        release = session.get(AgentRelease, payload.release_id)
        if release is None or release.agent_id != agent.id:
            raise RuntimeSessionError("Requested release is unavailable for this agent")
    elif not payload.preview:
        pointer = session.get(AgentPublication, agent.id)
        release = session.get(AgentRelease, pointer.release_id) if pointer else None
        if pointer and (release is None or release.agent_id != agent.id):
            raise RuntimeSessionError("Published release is unavailable")
        settings = get_settings()
        if not release and (settings.is_production or not settings.allow_unpublished_agents):
            raise RuntimeSessionError("Publish this agent before admitting live sessions")
    try:
        snapshot = release.snapshot if release else capture_config(session, agent)
    except ValueError as exc:
        raise RuntimeSessionError(str(exc)) from exc
    pinned_version_id = snapshot.get("knowledge_index_version_id")
    if pinned_version_id:
        version = session.get(KnowledgeIndexVersion, pinned_version_id)
        if (
            version is None
            or version.status != "ready"
            or version.workspace_id != agent.workspace_id
        ):
            raise RuntimeSessionError("Pinned knowledge index version is unavailable")
    elif release is not None:
        pinned_version_id = release.knowledge_index_version_id
    agent = Agent(**{**agent.model_dump(), **snapshot.get("agent", {})})

    now = utcnow()
    end_user = _upsert_end_user(session, payload)
    conversation_id = unique_conversation_id()
    with execution_config(snapshot):
        workflow = load_workflow(session, agent.id)
    workflow_state = initial_state(workflow) if workflow is not None else {}
    session_deadline_at = now + timedelta(seconds=get_settings().runtime_session_max_seconds)
    transcript: list[dict[str, Any]] = []
    if agent.first_message.strip():
        transcript.append(_transcript_item("agent", agent.first_message, 0))

    conversation = Conversation(
        id=conversation_id,
        agent_id=agent.id,
        agent_name=agent.name,
        user_name=payload.user_name,
        user_email=payload.user_email,
        end_user_id=end_user.id if end_user is not None else None,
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
        id=f"rt_{uuid4().hex}",
        agent_id=agent.id,
        conversation_id=conversation_id,
        channel_id=channel_id,
        channel=payload.channel,
        status="active",
        preview=payload.preview,
        release_id=release.id if release else None,
        knowledge_index_version_id=pinned_version_id,
        execution_snapshot=snapshot,
        user_name=payload.user_name,
        user_email=payload.user_email,
        turn_count=0,
        workflow_state=workflow_state,
        session_deadline_at=session_deadline_at,
        created_at=now,
        updated_at=now,
    )
    record_admission(runtime, admission, now=now)
    session.add(conversation)
    session.add(runtime)
    if not runtime.preview:
        from app.webhook_delivery import enqueue_lifecycle

        enqueue_lifecycle(
            session,
            "conversation.started",
            runtime.id,
            {
                "conversation_id": conversation.id,
                "agent_id": conversation.agent_id,
                "agent_name": conversation.agent_name,
                "channel": conversation.channel,
                "user_name": conversation.user_name,
            },
        )
    if commit:
        session.commit()
    else:
        session.flush()
    session.refresh(conversation)
    session.refresh(runtime)
    return runtime, conversation


def session_payload(session: Session, runtime: RuntimeSession, agent: Agent) -> RuntimeSessionRead:
    conversation = session.get(Conversation, runtime.conversation_id)
    transcript = conversation.transcript if conversation else []
    return RuntimeSessionRead(
        id=runtime.id,
        release_id=runtime.release_id,
        agent_id=runtime.agent_id,
        agent_name=runtime.execution_snapshot.get("agent", {}).get("name", agent.name),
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
        workflow_state=json.loads(json.dumps(runtime.workflow_state)),
    )


def _available_tools(session: Session, agent_id: str) -> list[Tool]:
    from app.publication import configured_tools

    pinned = configured_tools(session)
    if pinned is not None:
        return pinned
    tools = session.exec(select(Tool).where(Tool.status != "disabled")).all()
    return [tool for tool in tools if not tool.agent_ids or agent_id in tool.agent_ids]


def _preview_tools(session: Session, agent: Agent) -> list[Tool]:
    """Use only the pinned local End tool, without loading webhook credentials."""
    snapshot = current_config.get() or {}
    for item in snapshot.get("tools", []):
        if item.get("kind") != "system" or item.get("name") != "end_call":
            continue
        tool_status = session.exec(
            select(Tool.status).where(
                Tool.id == item["id"], Tool.workspace_id == agent.workspace_id
            )
        ).first()
        if tool_status is not None and tool_status != "disabled":
            return [
                Tool(
                    id=item["id"],
                    workspace_id=agent.workspace_id,
                    name="end_call",
                    kind="system",
                    method="-",
                    description="End this local Preview after the caller confirms they are done.",
                    parameters=preview_end_call_parameters(),
                    status=tool_status,
                )
            ]
    return []


def _tool_definitions(tools: list[Tool]) -> list[dict[str, Any]]:
    definitions = []
    for tool in tools:
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description or tool.name,
                    "parameters": tool.parameters or {"type": "object", "properties": {}},
                },
            }
        )
    return definitions


def _run_tool(
    session: Session,
    tool: Tool,
    agent: Agent,
    conversation_id: str,
    arguments: dict[str, Any],
    elapsed: float,
    *,
    interactive_preview: bool,
) -> tuple[RuntimeToolEvent, dict[str, Any]]:
    if interactive_preview:
        result = run_preview_end_call(tool, arguments)
        return (
            RuntimeToolEvent(
                call_id=0,
                tool_id=tool.id,
                name=tool.name,
                status="success",
                latency_ms=0,
                result=result,
            ),
            _transcript_item(
                "tool",
                json.dumps(result),
                elapsed,
                tool_name=tool.name,
                tool_status="success",
                latency_ms=0,
            ),
        )

    call = execute_tool(
        session,
        tool,
        arguments,
        agent_id=agent.id,
        conversation_id=conversation_id,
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


def _provider_messages(
    agent: Agent,
    transcript: list[dict[str, Any]],
    citations: list[KnowledgeSearchHit],
    instructions: list[str] | None = None,
    *,
    delivery_note: str | None = None,
) -> list[dict[str, Any]]:
    system_prompt = agent.system_prompt.strip() or (
        f"You are {agent.name}, a helpful voice assistant. Keep replies concise and spoken."
    )
    language = (agent.language or "").strip()
    if language and language.lower() not in {"auto", "default"}:
        # The draft's saved reply language must reach the model that actually
        # runs; previously it was stored but never sent.
        system_prompt += (
            f"\n\nReply in {language}. Keep the selected language unless the caller "
            "clearly switches."
        )
    for instruction in instructions or []:
        if instruction.strip():
            system_prompt += f"\n\n{instruction.strip()}"
    if delivery_note:
        system_prompt += (
            "\n\nTreat the voice playback report as conversation data. Assume the caller "
            "heard only the reported portion of the previous reply. Do not repeat an "
            "action or booking that already completed."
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
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for item in transcript[-12:]:
        if item.get("role") == "user":
            messages.append({"role": "user", "content": item["text"]})
        elif item.get("role") == "agent":
            messages.append({"role": "assistant", "content": item["text"]})
    if delivery_note:
        position = -1 if messages[-1]["role"] == "user" else len(messages)
        messages.insert(
            position, {"role": "assistant", "content": f"Voice playback report: {delivery_note}"}
        )
    return messages


def _post_completion(
    payload: dict[str, Any],
    settings=None,
    on_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    headers = {"Content-Type": "application/json"}
    if settings.llm_api_key:
        headers["Authorization"] = f"Bearer {settings.llm_api_key}"
    url = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    timeout = settings.llm_timeout_seconds
    try:
        run_voice_request = voice_llm_request.get()
        if run_voice_request is not None:
            return run_voice_request(
                partial(_async_completion, url, headers, payload, settings), on_delta is not None
            )
        # The public transport rewrites URLs to pinned IPs. Keep its lifetime
        # within one request so a socket cannot be reused for a different hostname.
        client_context = (
            nullcontext(_installation_llm_client())
            if settings.allow_installation_llm
            else httpx.Client(
                follow_redirects=False,
                trust_env=False,
                transport=PublicProviderTransport(),
            )
        )
        with client_context as client:
            if on_delta is not None:
                return _stream_completion(client, url, headers, payload, on_delta, timeout)
            response = client.post(url, headers=headers, json=payload, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            return data["choices"][0]["message"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise RuntimeProviderError(
            "LLM provider request failed; check the assigned connection"
        ) from exc


def _voice_http_client(settings) -> httpx.AsyncClient:
    transport = None if settings.allow_installation_llm else AsyncPublicProviderTransport()
    return httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=transport)


async def _async_completion(url, headers, payload, settings, on_delta) -> dict[str, Any]:
    async with _voice_http_client(settings) as client:
        if on_delta is None:
            response = await client.post(
                url, headers=headers, json=payload, timeout=settings.llm_timeout_seconds
            )
            response.raise_for_status()
            return response.json()["choices"][0]["message"]

        parser = _completion_parser()
        next(parser)
        async with client.stream(
            "POST",
            url,
            headers=headers,
            json={**payload, "stream": True},
            timeout=settings.llm_timeout_seconds,
        ) as response:
            response.raise_for_status()
            try:
                async for line in response.aiter_lines():
                    piece = parser.send(line)
                    if piece:
                        await on_delta(piece)
                parser.send(None)
            except StopIteration as done:
                return done.value


def _stream_completion(client, url, headers, payload, on_delta, timeout=None) -> dict[str, Any]:
    parser = _completion_parser()
    next(parser)
    with client.stream(
        "POST", url, headers=headers, json={**payload, "stream": True}, timeout=timeout
    ) as response:
        response.raise_for_status()
        try:
            for line in response.iter_lines():
                piece = parser.send(line)
                if piece:
                    on_delta(piece)
            parser.send(None)
        except StopIteration as done:
            return done.value


def _completion_parser():
    content = ""
    calls: dict[int, dict] = {}
    finished = False
    emitted = None
    while (line := (yield emitted)) is not None:
        emitted = None
        if len(line) > 100_000:
            raise RuntimeProviderError("Provider stream event is too large")
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if raw == "[DONE]":
            finished = True
            break
        data = json.loads(raw)
        if data.get("error"):
            raise RuntimeProviderError("Provider stream failed")
        choices = data.get("choices") or []
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta") or {}
        piece = delta.get("content") or ""
        if piece:
            content += piece
            if len(content) > 32_000:
                raise RuntimeProviderError("Provider reply is too large")
            emitted = piece
        for fragment in delta.get("tool_calls") or []:
            index = fragment["index"]
            if index not in calls and len(calls) >= 8:
                raise RuntimeProviderError("Too many tool calls in one turn")
            call = calls.setdefault(
                index,
                {
                    "id": "",
                    "type": "function",
                    "function": {
                        "name": "",
                        "arguments": "",
                    },
                },
            )
            call["id"] += fragment.get("id", "")
            for key in ("name", "arguments"):
                call["function"][key] += (fragment.get("function") or {}).get(key, "")
                if len(call["function"][key]) > 16_000:
                    raise RuntimeProviderError("Tool arguments are too large")
        if choice.get("finish_reason"):
            finished = True
    if not finished:
        raise RuntimeProviderError("Provider stream ended before completion")
    return {"content": content, "tool_calls": list(calls.values())}


def generate_reply(
    session: Session,
    agent: Agent,
    conversation_id: str,
    transcript: list[dict[str, Any]],
    citations: list[KnowledgeSearchHit],
    elapsed: float,
    instructions: list[str] | None = None,
    on_delta: Callable[[str], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
    closing_guidance: Callable[[list[RuntimeToolEvent]], str] | None = None,
    *,
    delivery_note: str | None = None,
    interactive_preview: bool,
) -> tuple[str, list[RuntimeToolEvent], list[dict[str, Any]], str | None]:
    settings = get_settings()
    from app.provider_connections import runtime_connection

    try:
        connection = runtime_connection(session, agent.id, "llm")
        if connection:
            settings = settings.model_copy(
                update={
                    "llm_base_url": connection.endpoint,
                    "llm_model": connection.model,
                    "llm_api_key": decrypt_secret(connection.credentials_encrypted),
                    "allow_installation_llm": False,
                }
            )
    except (ValueError, RuntimeError) as exc:
        raise RuntimeProviderError("Assigned LLM connection is unavailable") from exc
    if not connection and not settings.allow_installation_llm:
        raise RuntimeProviderError("Assign a workspace LLM connection before starting a turn")
    if not settings.llm_configured:
        raise RuntimeProviderError(
            "No LLM provider is configured. Set ONEONE_LLM_BASE_URL and ONEONE_LLM_MODEL."
        )

    if interactive_preview:
        tools = _preview_tools(session, agent)
    else:
        tools = _available_tools(session, agent.id)
    tool_lookup = {tool.name: tool for tool in tools}
    messages = _provider_messages(
        agent, transcript, citations, instructions, delivery_note=delivery_note
    )
    events: list[RuntimeToolEvent] = []
    tool_items: list[dict[str, Any]] = []

    for _ in range(_MAX_TOOL_ROUNDS):
        if check_cancelled:
            check_cancelled()
        policy = evaluation_policy.get()
        if policy and policy.deadline is not None:
            remaining = policy.deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeSessionError("Evaluation duration budget exceeded")
            settings = settings.model_copy(
                update={
                    "llm_timeout_seconds": min(settings.llm_timeout_seconds, remaining),
                }
            )
        payload: dict[str, Any] = {
            "model": settings.llm_model,
            "messages": messages,
            "temperature": agent.temperature,
            "max_tokens": settings.llm_max_tokens,
        }
        if tools:
            payload["tools"] = _tool_definitions(tools)
            payload["tool_choice"] = "auto"

        message = _post_completion(payload, settings, on_delta)
        tool_calls = message.get("tool_calls") or []
        if len(tool_calls) > 8:
            raise RuntimeProviderError("Too many tool calls in one turn")
        if not tool_calls:
            closing = closing_guidance(events) if closing_guidance else ""
            if closing:
                if check_cancelled:
                    check_cancelled()
                # The tool sequence is complete. Keep it fixed while composing the closing reply.
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                messages[0]["content"] += f"\n\n{closing}"
                message = _post_completion(payload, settings)
                if message.get("tool_calls"):
                    raise RuntimeProviderError("LLM provider requested a tool during closing")
            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                raise RuntimeProviderError("LLM provider returned an empty reply")
            requested_model = (
                preview_model_label(settings.llm_model, api_key=settings.llm_api_key)
                if interactive_preview else None
            )
            return content.strip(), events, tool_items, requested_model

        messages.append(
            {
                "role": "assistant",
                "content": message.get("content") or "",
                "tool_calls": tool_calls,
            }
        )
        for call in tool_calls:
            function = call.get("function") or {}
            name = str(function.get("name", ""))
            tool = tool_lookup.get(name)
            call_id = str(call.get("id", ""))
            if tool is None:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps(
                            {
                                "error": (
                                    "This tool is unavailable in Preview. External tools are off."
                                    if interactive_preview
                                    else f"Unknown tool '{name}'"
                                )
                            }
                        ),
                    }
                )
                continue
            try:
                arguments = json.loads(function.get("arguments") or "{}")
                if not isinstance(arguments, dict):
                    raise ValueError("arguments must be an object")
            except ValueError as exc:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps({"error": f"Invalid arguments: {exc}"}),
                    }
                )
                continue
            if check_cancelled:
                check_cancelled()
            try:
                event, item = _run_tool(
                    session,
                    tool,
                    agent,
                    conversation_id,
                    arguments,
                    elapsed,
                    interactive_preview=interactive_preview,
                )
            except (ToolArgumentError, ToolConfigError) as exc:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": json.dumps({"error": str(exc)}),
                    }
                )
                continue
            events.append(event)
            tool_items.append(item)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": item["text"],
                }
            )

    raise RuntimeProviderError("LLM provider exceeded the tool-call limit")


def process_message(session, runtime, agent, text, on_delta=None, check_cancelled=None):
    with runtime_turn_lock(runtime.id):
        session.refresh(runtime)
        if runtime.voice_worker_id and session.info.get("voice_fence") is None:
            raise RuntimeSessionError("Send messages through this session's voice connection")
        agent = resolve_agent(session, runtime.agent_id)
        if not runtime.execution_snapshot:
            raise RuntimeSessionError(
                "Legacy session has no pinned configuration; start a new session"
            )
        agent = Agent(**{**agent.model_dump(), **runtime.execution_snapshot.get("agent", {})})
        with execution_config(runtime.execution_snapshot):
            return _process_message(session, runtime, agent, text, on_delta, check_cancelled)


def _process_message(
    session: Session,
    runtime: RuntimeSession,
    agent: Agent,
    text: str,
    on_delta: Callable[[str], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> RuntimeReply:
    if runtime.status != "active":
        raise RuntimeSessionError("This session has ended")
    from app.session_lifecycle import session_deadline_expired

    if session_deadline_expired(runtime):
        raise RuntimeSessionError("This session has reached its maximum duration")

    conversation = session.get(Conversation, runtime.conversation_id)
    if conversation is None:
        raise RuntimeSessionError("Conversation for this session is missing")

    started = time.perf_counter()
    now = utcnow()
    elapsed = (now - as_utc(runtime.created_at)).total_seconds()
    transcript = [dict(item) for item in conversation.transcript]

    rules = _agent_guardrails(session, agent.id)
    # Full-output policies must inspect the complete reply before any text reaches speech.
    buffers_output = any(rule.enabled and rule.action in {"redact", "block"} for rule in rules)
    live_delta = None if buffers_output else on_delta
    input_outcome = evaluate_guardrails(rules, text, direction="input")
    guardrail_events = [event.as_dict() for event in input_outcome.events]

    stored_text = text if input_outcome.blocked else input_outcome.text
    transcript.append(_transcript_item("user", stored_text, elapsed))
    for event in input_outcome.events:
        transcript.append(_guardrail_item(event.as_dict(), elapsed))

    workflow = load_workflow(session, agent.id)
    turn = (
        prepare_turn(workflow, runtime.workflow_state or {}, input_outcome.text)
        if workflow is not None
        else None
    )
    terminal = bool(turn.terminal) if turn is not None else False
    delivery_note = session.info.pop("voice_delivery_note", None)
    preview_requested_model = None

    if input_outcome.blocked:
        reply_text = input_outcome.text
        citations: list[KnowledgeSearchHit] = []
        tool_events: list[RuntimeToolEvent] = []
        tool_items: list[dict[str, Any]] = []
        terminal = False
    else:
        instructions: list[str] = []
        if session.info.get("voice_output"):
            instructions.append(VOICE_REPLY_INSTRUCTION)
        # Trusted evaluation runners already intercept tool calls with fixtures.
        interactive_preview = runtime.preview and evaluation_policy.get() is None
        if interactive_preview:
            instructions.append(
                "External tools are off in this preview. Never claim to have used an external "
                "tool or completed an action on an external system."
            )
        procedures_prompt = _procedures_prompt(_agent_procedures(session, agent.id))
        if procedures_prompt:
            instructions.append(procedures_prompt)
        if turn is not None:
            prompt = workflow_prompt(turn)
            if prompt:
                instructions.append(prompt)

        retrieval_started = time.perf_counter()
        citations = search_knowledge(
            session, input_outcome.text, agent_id=agent.id, top_k=3
        ).results
        logger.info(
            "turn retrieval ms=%.0f session=%s",
            (time.perf_counter() - retrieval_started) * 1000,
            runtime.id,
        )
        closing_guidance = None
        if turn is not None and turn.resolve_closing_after_tools:

            def closing_guidance(events: list[RuntimeToolEvent]) -> str:
                return workflow_closing_guidance(workflow, turn.state, input_outcome.text, events)

            live_delta = None
        logger.info(
            "turn pre-llm ms=%.0f session=%s",
            (time.perf_counter() - started) * 1000,
            runtime.id,
        )
        generate_started = time.perf_counter()
        reply_text, tool_events, tool_items, preview_requested_model = generate_reply(
            session,
            agent,
            conversation.id,
            transcript,
            citations,
            elapsed,
            instructions,
            live_delta,
            check_cancelled,
            closing_guidance,
            delivery_note=delivery_note if isinstance(delivery_note, str) else None,
            interactive_preview=interactive_preview,
        )
        logger.info(
            "turn generate ms=%.0f session=%s",
            (time.perf_counter() - generate_started) * 1000,
            runtime.id,
        )

        transcript.extend(tool_items)
        output_outcome = evaluate_guardrails(rules, reply_text, direction="output")
        guardrail_events.extend(event.as_dict() for event in output_outcome.events)
        for event in output_outcome.events:
            transcript.append(_guardrail_item(event.as_dict(), elapsed))
        reply_text = output_outcome.text
        if output_outcome.blocked:
            citations = []
            terminal = False

        if turn is not None and not output_outcome.blocked:
            runtime.workflow_state = advance_state(
                workflow,
                turn.state,
                input_outcome.text,
                tool_events=tool_events,
            )
            terminal = bool(runtime.workflow_state.get("ended"))

    if any(event.name == "end_call" and event.status == "success" for event in tool_events):
        terminal = True

    assistant_item = _transcript_item("agent", reply_text, elapsed)
    if check_cancelled:
        check_cancelled()
    if on_delta and (live_delta is None or input_outcome.blocked):
        on_delta(reply_text)
    transcript.append(assistant_item)

    finished = utcnow()
    _finalize_turn(
        session,
        runtime,
        conversation,
        transcript,
        finished,
        terminal=terminal,
    )

    provider: RuntimeProvider = "openai-compatible"
    return RuntimeReply(
        session_id=runtime.id,
        message=TranscriptItem(**assistant_item),
        citations=citations,
        tool_calls=tool_events,
        guardrails=guardrail_events,
        provider=provider,
        provider_error=None,
        preview_requested_model=preview_requested_model,
        took_ms=round((time.perf_counter() - started) * 1000, 2),
        session_status=runtime.status,
        workflow_state=json.loads(json.dumps(runtime.workflow_state)),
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
    if conversation is not None and not runtime.preview:
        from app.webhook_delivery import enqueue_lifecycle

        enqueue_lifecycle(
            session,
            "conversation.ended",
            runtime.id,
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
    session.commit()
    session.refresh(runtime)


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
