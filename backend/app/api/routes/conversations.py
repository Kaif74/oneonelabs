from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlalchemy.orm import load_only
from sqlmodel import Session, select
from sqlmodel.sql.expression import SelectOfScalar

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import Agent, Conversation
from app.schemas import (
    Channel,
    ConversationCreate,
    ConversationInboxItem,
    ConversationInboxPage,
    ConversationList,
    ConversationRead,
    ConversationSummary,
    ConversationUpdate,
    Sentiment,
)
from app.services import unique_conversation_id

router = APIRouter(tags=["conversations"], prefix="/conversations")


def get_conversation_or_404(session: Session, conversation_id: str) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail=f"Conversation '{conversation_id}' not found")
    return conversation


def _has_preview_tag(session: Session):
    if session.get_bind().dialect.name == "postgresql":
        tags = func.json_array_elements_text(Conversation.tags).table_valued("value")
    else:
        tags = func.json_each(Conversation.tags).table_valued("value")
    return select(tags.c.value).where(tags.c.value == "preview").exists()


@dataclass(frozen=True)
class ConversationPageQuery:
    statement: SelectOfScalar[Conversation]
    total: int
    limit: int
    offset: int


def _conversation_page_query(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    channel: Annotated[Channel | None, Query()] = None,
    sentiment: Annotated[Sentiment | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    outcome: Annotated[str | None, Query(max_length=40)] = None,
    include_previews: Annotated[
        bool, Query(description="Include preview conversations (default for existing clients).")
    ] = True,
    sort_order: Annotated[Literal["newest", "oldest"], Query()] = "newest",
) -> ConversationPageQuery:
    limit, offset = pagination

    filters = []
    if agent_id is not None:
        filters.append(Conversation.agent_id == agent_id)
    if channel is not None:
        filters.append(Conversation.channel == channel)
    if sentiment is not None:
        filters.append(Conversation.sentiment == sentiment)
    if outcome is not None:
        filters.append(Conversation.outcome == outcome)
    if not include_previews:
        filters.append(~_has_preview_tag(session))
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Conversation.user_name).like(term),
                func.lower(Conversation.summary).like(term),
                func.lower(Conversation.outcome).like(term),
                func.lower(Conversation.id).like(term),
            )
        )

    count_statement = select(func.count()).select_from(Conversation).where(*filters)
    total = session.exec(count_statement).one()

    sort_columns = (Conversation.started_at, Conversation.id)
    ordering = [
        column.desc() if sort_order == "newest" else column.asc() for column in sort_columns
    ]
    statement = (
        select(Conversation)
        .where(*filters)
        .order_by(*ordering)
        .offset(offset)
        .limit(limit)
    )
    return ConversationPageQuery(statement, total, limit, offset)


ConversationPageDep = Annotated[ConversationPageQuery, Depends(_conversation_page_query)]


@router.get("", response_model=ConversationList)
def list_conversations(session: WorkspaceSessionDep, page: ConversationPageDep) -> ConversationList:
    return ConversationList(
        items=list(session.exec(page.statement)),
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/inbox/summaries", response_model=ConversationInboxPage)
def list_inbox_summaries(
    session: WorkspaceSessionDep, page: ConversationPageDep, response: Response
) -> ConversationInboxPage:
    # Project only the inbox, inspector metadata, and CSV columns. Do not load
    # or serialize transcript bodies until an authorized detail request.
    statement = page.statement.options(
        load_only(
            Conversation.id,
            Conversation.agent_id,
            Conversation.agent_name,
            Conversation.user_name,
            Conversation.user_email,
            Conversation.channel,
            Conversation.outcome,
            Conversation.sentiment,
            Conversation.duration_sec,
            Conversation.cost,
            Conversation.llm_cost,
            Conversation.started_at,
            Conversation.summary,
            Conversation.tags,
            Conversation.score,
            Conversation.evaluation,
            raiseload=True,
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return ConversationInboxPage(
        items=[ConversationInboxItem.model_validate(item) for item in session.exec(statement)],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/recent/summaries", response_model=list[ConversationSummary])
def list_recent_conversations(
    session: WorkspaceSessionDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
) -> list[ConversationSummary]:
    statement = (
        select(Conversation)
        .options(
            load_only(
                Conversation.id,
                Conversation.agent_id,
                Conversation.agent_name,
                Conversation.user_name,
                Conversation.channel,
                Conversation.outcome,
                Conversation.duration_sec,
                Conversation.cost,
                Conversation.started_at,
                Conversation.summary,
            )
        )
        .where(~_has_preview_tag(session))
        .order_by(Conversation.started_at.desc(), Conversation.id.desc())
        .limit(limit)
    )
    if agent_id is not None:
        statement = statement.where(Conversation.agent_id == agent_id)
    return [ConversationSummary.model_validate(item) for item in session.exec(statement)]


@router.post("", response_model=ConversationRead, status_code=status.HTTP_201_CREATED)
def create_conversation(payload: ConversationCreate, session: WorkspaceSessionDep) -> Conversation:
    agent = session.get(Agent, payload.agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent '{payload.agent_id}' not found")

    conversation_id = payload.id or unique_conversation_id()
    if session.get(Conversation, conversation_id) is not None:
        raise HTTPException(
            status_code=409, detail=f"Conversation '{conversation_id}' already exists"
        )

    data = payload.model_dump(exclude={"id", "transcript", "evaluation", "started_at"})
    conversation = Conversation(
        id=conversation_id,
        agent_name=agent.name,
        started_at=payload.started_at or datetime.now(UTC),
        transcript=[item.model_dump() for item in payload.transcript],
        evaluation=payload.evaluation.model_dump(),
        **data,
    )
    session.add(conversation)
    from app.webhook_delivery import enqueue_lifecycle

    enqueue_lifecycle(
        session,
        "conversation.started",
        f"{conversation.id}:{conversation.started_at.isoformat()}",
        {
            "conversation_id": conversation.id,
            "agent_id": conversation.agent_id,
            "agent_name": conversation.agent_name,
            "channel": conversation.channel,
            "user_name": conversation.user_name,
        },
    )
    session.commit()
    session.refresh(conversation)
    return conversation


@router.get("/{conversation_id}", response_model=ConversationRead)
def get_conversation(conversation_id: str, session: WorkspaceSessionDep) -> Conversation:
    return get_conversation_or_404(session, conversation_id)


@router.patch("/{conversation_id}", response_model=ConversationRead)
def update_conversation(
    conversation_id: str, payload: ConversationUpdate, session: WorkspaceSessionDep
) -> Conversation:
    conversation = get_conversation_or_404(session, conversation_id)
    data = payload.model_dump(exclude_unset=True)

    transcript = data.pop("transcript", None)
    evaluation = data.pop("evaluation", None)
    if transcript is not None:
        conversation.transcript = transcript
    if evaluation is not None:
        conversation.evaluation = evaluation

    for field, value in data.items():
        setattr(conversation, field, value)

    session.add(conversation)
    session.commit()
    session.refresh(conversation)
    return conversation


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(conversation_id: str, session: WorkspaceSessionDep) -> Response:
    conversation = get_conversation_or_404(session, conversation_id)
    # Recording media is private, so deleting a conversation must also request
    # deletion of local and carrier copies. Deletion intent is durable and the
    # conversation delete proceeds even when the async cleanup is still pending.
    from app.recordings import request_recordings_for_conversation

    request_recordings_for_conversation(
        session, conversation_id, reason="conversation_deleted"
    )
    session.delete(conversation)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
