"""Read stored call evidence without rerunning a call or any tool."""

import re
from datetime import UTC, datetime
from math import isfinite
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Response
from pydantic import BaseModel
from sqlmodel import col, select

from app.api.deps import AdminDep, WorkspaceSessionDep
from app.models import Call, CarrierEvent, Conversation, RuntimeSession, ToolCall

router = APIRouter(prefix="/replay", tags=["replay"])

EVENT_LIMIT = 100
TRANSITION_LIMIT = 50
NODE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
CALL_STATES = {"in_progress", "completed", "missed", "failed", "voicemail"}
CARRIER_STATES = {
    "queued",
    "initiated",
    "ringing",
    "in-progress",
    "completed",
    "busy",
    "no-answer",
    "canceled",
    "failed",
}
TRANSITION_REASONS = {"automatic", "condition", "fallback"}
CONDITION_TYPES = {"always", "caller_text", "tool_result"}
Coverage = Literal["recorded", "partial", "not_recorded"]


class CarrierReplayEvent(BaseModel):
    event: str
    status: str | None
    occurred_at: datetime | None
    received_at: datetime


class ToolReplayEvent(BaseModel):
    id: int
    tool_id: str | None
    status: str
    status_code: int | None
    attempts: int | None
    latency_ms: float | None
    created_at: datetime


class WorkflowReplayEvent(BaseModel):
    from_node_id: str
    to_node_id: str
    turn: int
    reason: str
    condition_type: str | None
    tool_call_id: int | None


class ReplayCoverage(BaseModel):
    carrier: Coverage
    workflow: Coverage
    tools: Coverage


class CallReplayRead(BaseModel):
    call_id: str
    agent_id: str | None
    conversation_id: str | None
    runtime_session_id: str | None
    release_id: str | None
    direction: str
    status: str
    started_at: datetime
    ended_at: datetime | None
    duration_sec: int | None
    coverage: ReplayCoverage
    carrier_events: list[CarrierReplayEvent]
    workflow_transitions: list[WorkflowReplayEvent]
    tool_events: list[ToolReplayEvent]


def _utc(value: datetime) -> datetime:
    # SQLite stores application timestamps in UTC without an offset.
    return value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _timestamp(value: datetime | None) -> datetime | None:
    return _utc(value) if value is not None else None


def _integer(value: object, minimum: int = 0, maximum: int = 2**63 - 1) -> int | None:
    if type(value) is int and minimum <= value <= maximum:
        return value
    return None


def _bounded_latency(value: object) -> float | None:
    if type(value) in (int, float) and 0 <= value <= 86_400_000 and isfinite(value):
        return float(value)
    return None


def _known(value: object, allowed: set[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _coverage(size: int, partial: bool) -> Coverage:
    return "partial" if partial else "recorded" if size else "not_recorded"


def _workflow_events(
    raw: object, total: object, tool_call_ids: set[int]
) -> tuple[list[WorkflowReplayEvent], Coverage]:
    # Persisted transition order is known, but timestamps don't exist. Do not
    # assign times based on the neighboring tool or carrier events.
    if not isinstance(raw, list):
        return [], _coverage(0, raw is not None or (_integer(total) or 0) > 0)
    partial = len(raw) > TRANSITION_LIMIT or (_integer(total) or 0) > len(raw)
    events: list[WorkflowReplayEvent] = []
    for item in raw[-TRANSITION_LIMIT:]:
        if not isinstance(item, dict):
            partial = True
            continue
        source, target = item.get("from"), item.get("to")
        turn = _integer(item.get("turn"))
        if (
            not isinstance(source, str)
            or not isinstance(target, str)
            or not NODE_ID.fullmatch(source)
            or not NODE_ID.fullmatch(target)
            or turn is None
        ):
            partial = True
            continue
        condition = item.get("condition")
        call_id = _integer(item.get("tool_call_id"), 1)
        events.append(
            WorkflowReplayEvent(
                from_node_id=source,
                to_node_id=target,
                turn=turn,
                reason=_known(item.get("reason"), TRANSITION_REASONS) or "unknown",
                condition_type=(
                    _known(condition.get("type"), CONDITION_TYPES)
                    if isinstance(condition, dict)
                    else None
                ),
                tool_call_id=call_id if call_id in tool_call_ids else None,
            )
        )
    return events, _coverage(len(events), partial)


@router.get("/calls/{call_id}", response_model=CallReplayRead)
def get_call_replay(
    call_id: Annotated[str, Path(min_length=1, max_length=64)],
    session: WorkspaceSessionDep,
    admin: AdminDep,
    response: Response,
) -> CallReplayRead:
    """Read recent stored evidence for a call, not its transcript or media.

    This API does not initialize runtime, access a carrier, or invoke tools.
    Carrier events are ordered by receipt time, tool events by record creation
    time, and workflow transitions by their saved order. Missing or partial
    evidence does not imply the corresponding activity never happened.
    """
    if admin.is_api_key:
        # Scoped keys default-deny. Legacy role keys also must not gain access
        # to the new QA surface simply by inheriting their owner's role.
        raise HTTPException(403, "Call replay requires an interactive session")
    response.headers["Cache-Control"] = "private, no-store"

    call = session.exec(
        select(
            Call.id,
            Call.agent_id,
            Call.conversation_id,
            Call.runtime_session_id,
            Call.direction,
            Call.status,
            Call.started_at,
            Call.ended_at,
            Call.duration_sec,
        ).where(Call.id == call_id)
    ).one_or_none()
    if call is None:
        raise HTTPException(404, "Call not found")

    # Resolve only the exact stored link (never a current release or the
    # latest runtime for an agent). No execution snapshot is read.
    runtime = None
    if call.runtime_session_id:
        statement = select(
            RuntimeSession.id,
            RuntimeSession.conversation_id,
            RuntimeSession.release_id,
            col(RuntimeSession.workflow_state)["transitions"].label("transitions"),
            col(RuntimeSession.workflow_state)["transition_count"].label("transition_count"),
        ).where(
            RuntimeSession.id == call.runtime_session_id,
            RuntimeSession.channel == "Phone",
            col(RuntimeSession.preview).is_(False),
        )
        if call.agent_id:
            statement = statement.where(RuntimeSession.agent_id == call.agent_id)
        if call.conversation_id:
            statement = statement.where(RuntimeSession.conversation_id == call.conversation_id)
        runtime = session.exec(statement).one_or_none()

    conversation_id = call.conversation_id or (runtime.conversation_id if runtime else None)
    if conversation_id:
        conversation_query = select(Conversation.id, Conversation.tags).where(
            Conversation.id == conversation_id, Conversation.channel == "Phone"
        )
        if call.agent_id:
            conversation_query = conversation_query.where(Conversation.agent_id == call.agent_id)
        conversation = session.exec(conversation_query).one_or_none()
        if conversation is None or "preview" in (conversation.tags or []):
            conversation_id = None
            runtime = None

    carrier_rows = session.exec(
        select(
            CarrierEvent.event_type,
            CarrierEvent.call_status,
            CarrierEvent.occurred_at,
            CarrierEvent.received_at,
        )
        .where(CarrierEvent.call_id == call.id)
        .order_by(col(CarrierEvent.received_at).desc(), col(CarrierEvent.id).desc())
        .limit(EVENT_LIMIT + 1)
    ).all()
    carrier_events = [
        CarrierReplayEvent(
            event=_known(row.event_type, {"inbound", "status"}) or "unknown",
            status=_known(row.call_status, CARRIER_STATES),
            occurred_at=_timestamp(row.occurred_at),
            received_at=_utc(row.received_at),
        )
        for row in reversed(carrier_rows[:EVENT_LIMIT])
    ]

    tool_rows = []
    if conversation_id:
        tool_query = select(
            ToolCall.id,
            ToolCall.tool_id,
            ToolCall.status,
            ToolCall.status_code,
            ToolCall.attempts,
            ToolCall.latency_ms,
            ToolCall.created_at,
        ).where(ToolCall.conversation_id == conversation_id)
        if call.agent_id:
            tool_query = tool_query.where(ToolCall.agent_id == call.agent_id)
        tool_rows = session.exec(
            tool_query.order_by(col(ToolCall.created_at).desc(), col(ToolCall.id).desc()).limit(
                EVENT_LIMIT + 1
            )
        ).all()
    tool_events = [
        ToolReplayEvent(
            id=row.id,
            tool_id=row.tool_id if NODE_ID.fullmatch(row.tool_id) else None,
            status=_known(row.status, {"success", "error"}) or "unknown",
            status_code=_integer(row.status_code, 100, 599),
            attempts=_integer(row.attempts, 1),
            latency_ms=_bounded_latency(row.latency_ms),
            created_at=_utc(row.created_at),
        )
        for row in reversed(tool_rows[:EVENT_LIMIT])
    ]

    workflow, workflow_coverage = _workflow_events(
        runtime.transitions if runtime else None,
        runtime.transition_count if runtime else None,
        {event.id for event in tool_events},
    )
    return CallReplayRead(
        call_id=call.id,
        agent_id=call.agent_id,
        conversation_id=conversation_id,
        runtime_session_id=runtime.id if runtime else None,
        release_id=runtime.release_id if runtime else None,
        direction=_known(call.direction, {"inbound", "outbound"}) or "unknown",
        status=_known(call.status, CALL_STATES) or "unknown",
        started_at=_utc(call.started_at),
        ended_at=_timestamp(call.ended_at),
        duration_sec=_integer(call.duration_sec) if call.ended_at is not None else None,
        coverage=ReplayCoverage(
            carrier=_coverage(len(carrier_events), len(carrier_rows) > EVENT_LIMIT),
            workflow=workflow_coverage,
            tools=_coverage(len(tool_events), len(tool_rows) > EVENT_LIMIT),
        ),
        carrier_events=carrier_events,
        workflow_transitions=workflow,
        tool_events=tool_events,
    )
