from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func
from sqlmodel import select

from app.analytics import agent_analytics, workspace_analytics
from app.api.deps import WorkspaceSessionDep
from app.models import AnalyticsDaily
from app.schemas import AgentAnalytics, AnalyticsAgentRead, WorkspaceAnalytics

router = APIRouter(tags=["analytics"], prefix="/analytics")


@router.get("/overview", response_model=WorkspaceAnalytics)
def analytics_overview(
    session: WorkspaceSessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> WorkspaceAnalytics:
    return workspace_analytics(session, days)


@router.get("/timeseries")
def analytics_timeseries(
    session: WorkspaceSessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
    agent_id: str | None = None,
) -> dict:
    try:
        analytics = (
            agent_analytics(session, agent_id, days)
            if agent_id
            else workspace_analytics(session, days)
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "days": analytics.days,
        "series": analytics.series,
        "stats": analytics.stats,
    }


@router.get("/agents", response_model=list[AnalyticsAgentRead])
def analytics_agents(
    session: WorkspaceSessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> list[AnalyticsAgentRead]:
    return workspace_analytics(session, days).by_agent


@router.get("/agents/{agent_id}", response_model=AgentAnalytics)
def analytics_agent(
    agent_id: str,
    session: WorkspaceSessionDep,
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> AgentAnalytics:
    try:
        return agent_analytics(session, agent_id, days)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/health")
def analytics_health(session: WorkspaceSessionDep) -> dict:
    snapshots = session.exec(
        select(func.count()).select_from(AnalyticsDaily)
    ).one()
    return {"status": "ok", "module": "analytics", "snapshots": snapshots}
