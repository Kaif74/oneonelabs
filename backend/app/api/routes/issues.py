from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func
from sqlmodel import select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import Agent, Conversation, Issue, utcnow
from app.schemas import (
    IssueCreate,
    IssueList,
    IssueRead,
    IssueSeverity,
    IssueStats,
    IssueStatus,
    IssueUpdate,
)

router = APIRouter(tags=["issues"], prefix="/issues")


@router.get("", response_model=IssueList)
def list_issues(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    issue_status: Annotated[IssueStatus | None, Query(alias="status")] = None,
    severity: Annotated[IssueSeverity | None, Query()] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
) -> IssueList:
    limit, offset = pagination
    filters = []
    if issue_status is not None:
        filters.append(Issue.status == issue_status)
    if severity is not None:
        filters.append(Issue.severity == severity)
    if agent_id:
        filters.append(Issue.agent_id == agent_id)
    total = session.exec(select(func.count()).select_from(Issue).where(*filters)).one()
    issues = session.exec(
        select(Issue)
        .where(*filters)
        .order_by(Issue.updated_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return IssueList(
        items=[IssueRead.model_validate(item, from_attributes=True) for item in issues],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/stats", response_model=IssueStats)
def issue_stats(session: WorkspaceSessionDep) -> IssueStats:
    rows = session.exec(select(Issue.status, func.count()).group_by(Issue.status)).all()
    counts = {status_value: count for status_value, count in rows}
    severity_rows = session.exec(
        select(Issue.severity, func.count()).group_by(Issue.severity)
    ).all()
    severity_counts = {value: count for value, count in severity_rows}
    return IssueStats(
        total=sum(counts.values()),
        open=counts.get("open", 0),
        investigating=counts.get("investigating", 0),
        resolved=counts.get("resolved", 0),
        ignored=counts.get("ignored", 0),
        critical=severity_counts.get("critical", 0),
        high=severity_counts.get("high", 0),
    )


@router.post("", response_model=IssueRead, status_code=status.HTTP_201_CREATED)
def create_issue(payload: IssueCreate, session: WorkspaceSessionDep) -> IssueRead:
    if payload.agent_id:
        if session.get(Agent, payload.agent_id) is None:
            raise HTTPException(status_code=404, detail="Agent not found")
    if payload.conversation_id:
        if session.get(Conversation, payload.conversation_id) is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
    issue = Issue(id=f"iss_{uuid4().hex[:12]}", **payload.model_dump())
    session.add(issue)
    session.commit()
    session.refresh(issue)
    return IssueRead.model_validate(issue, from_attributes=True)


@router.get("/{issue_id}", response_model=IssueRead)
def get_issue(issue_id: str, session: WorkspaceSessionDep) -> IssueRead:
    issue = session.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="Issue not found")
    return IssueRead.model_validate(issue, from_attributes=True)


@router.patch("/{issue_id}", response_model=IssueRead)
def update_issue(
    issue_id: str, payload: IssueUpdate, session: WorkspaceSessionDep
) -> IssueRead:
    issue = session.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="Issue not found")
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(issue, field, value)
    if data.get("status") == "resolved" and issue.resolved_at is None:
        issue.resolved_at = utcnow()
    if data.get("status") in {"open", "investigating", "ignored"}:
        issue.resolved_at = None
    issue.updated_at = utcnow()
    session.add(issue)
    session.commit()
    session.refresh(issue)
    return IssueRead.model_validate(issue, from_attributes=True)


@router.delete("/{issue_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_issue(issue_id: str, session: WorkspaceSessionDep) -> Response:
    issue = session.get(Issue, issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="Issue not found")
    session.delete(issue)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
