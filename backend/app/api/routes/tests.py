import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.evals import evaluate_test, run_read_payload
from app.models import Agent, AgentTest, TestRun, utcnow
from app.schemas import (
    BatchRunRequest,
    BatchRunResult,
    TestCreate,
    TestList,
    TestRead,
    TestRunList,
    TestRunRead,
    TestRunRequest,
    TestStats,
    TestStatus,
    TestType,
    TestUpdate,
)

router = APIRouter(tags=["tests"], prefix="/tests")


def get_test_or_404(session: Session, test_id: str) -> AgentTest:
    test = session.get(AgentTest, test_id)
    if test is None:
        raise HTTPException(status_code=404, detail=f"Test '{test_id}' not found")
    return test


def get_agent_or_422(session: Session, agent_id: str) -> Agent:
    agent = session.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status_code=422, detail=f"Unknown agent id: {agent_id}")
    return agent


def agent_lookup(session: Session) -> dict[str, Agent]:
    return {agent.id: agent for agent in session.exec(select(Agent)).all()}


def clean_list(values: list[str], limit: int = 4000) -> list[str]:
    return [value.strip()[:limit] for value in values if value.strip()]


def test_payload(test: AgentTest, agents: dict[str, Agent]) -> dict[str, Any]:
    agent = agents.get(test.agent_id)
    return {
        "id": test.id,
        "agent_id": test.agent_id,
        "agent_name": agent.name if agent else None,
        "name": test.name,
        "description": test.description,
        "type": test.type,
        "status": test.status,
        "pass_rate": test.pass_rate,
        "runs": test.runs,
        "last_run_at": test.last_run_at,
        "scenario": test.scenario,
        "success_criteria": test.success_criteria,
        "forbidden_phrases": test.forbidden_phrases,
        "expected_tools": test.expected_tools,
        "enabled": test.enabled,
        "turn_expectations": test.turn_expectations,
        "tool_fixtures": test.tool_fixtures,
        "created_at": test.created_at,
        "updated_at": test.updated_at,
    }


@router.get("", response_model=TestList)
def list_tests(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    test_type: Annotated[TestType | None, Query(alias="type")] = None,
    test_status: Annotated[TestStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> TestList:
    limit, offset = pagination
    filters = []
    if agent_id is not None:
        filters.append(AgentTest.agent_id == agent_id)
    if test_type is not None:
        filters.append(AgentTest.type == test_type)
    if test_status is not None:
        filters.append(AgentTest.status == test_status)
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(AgentTest.name).like(term),
                func.lower(AgentTest.description).like(term),
            )
        )

    total = session.exec(select(func.count()).select_from(AgentTest).where(*filters)).one()
    tests = session.exec(
        select(AgentTest)
        .where(*filters)
        .order_by(AgentTest.created_at.desc(), AgentTest.id)
        .offset(offset)
        .limit(limit)
    ).all()
    agents = agent_lookup(session)
    return TestList(
        items=[TestRead(**test_payload(test, agents)) for test in tests],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=TestRead, status_code=status.HTTP_201_CREATED)
def create_test(payload: TestCreate, session: WorkspaceSessionDep) -> TestRead:
    agent = get_agent_or_422(session, payload.agent_id)

    scenario = clean_list(payload.scenario, 2000)
    if not scenario:
        raise HTTPException(status_code=422, detail="A test needs at least one caller turn")
    _validate_expectations(payload.turn_expectations, len(scenario))

    test_id = payload.id or f"test_{uuid4().hex}"
    if session.get(AgentTest, test_id) is not None:
        raise HTTPException(status_code=409, detail=f"Test '{test_id}' already exists")

    test = AgentTest(
        id=test_id,
        agent_id=agent.id,
        name=payload.name.strip(),
        description=payload.description.strip(),
        type=payload.type,
        scenario=scenario,
        success_criteria=clean_list(payload.success_criteria, 400),
        forbidden_phrases=clean_list(payload.forbidden_phrases, 200),
        expected_tools=clean_list(payload.expected_tools, 64),
        enabled=payload.enabled,
        turn_expectations=[item.model_dump() for item in payload.turn_expectations],
        tool_fixtures={name: item.model_dump() for name, item in payload.tool_fixtures.items()},
    )
    session.add(test)
    session.commit()
    session.refresh(test)
    return TestRead(**test_payload(test, {agent.id: agent}))


@router.get("/stats", response_model=TestStats)
def test_stats(
    session: WorkspaceSessionDep,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
) -> TestStats:
    filters = [AgentTest.agent_id == agent_id] if agent_id else []
    tests = session.exec(select(AgentTest).where(*filters)).all()

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=7)
    run_filters = [TestRun.created_at >= cutoff]
    if agent_id:
        run_filters.append(TestRun.agent_id == agent_id)
    runs = session.exec(select(TestRun).where(*run_filters)).all()

    evaluated = [test for test in tests if test.runs > 0]
    return TestStats(
        suite=len(tests),
        passing=sum(1 for test in tests if test.status == "passed"),
        failing=sum(1 for test in tests if test.status == "failed"),
        not_run=sum(1 for test in tests if test.status == "not_run"),
        runs_7d=len(runs),
        avg_pass_rate=round(sum(test.pass_rate for test in evaluated) / len(evaluated), 1)
        if evaluated
        else 0,
        avg_latency_ms=round(sum(run.latency_ms for run in runs) / len(runs), 1) if runs else 0,
    )


@router.get("/runs", response_model=TestRunList)
def list_runs(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    test_id: Annotated[str | None, Query(max_length=64)] = None,
    agent_id: Annotated[str | None, Query(max_length=64)] = None,
    run_status: Annotated[str | None, Query(alias="status", max_length=16)] = None,
) -> TestRunList:
    limit, offset = pagination
    filters = []
    if test_id is not None:
        filters.append(TestRun.test_id == test_id)
    if agent_id is not None:
        filters.append(TestRun.agent_id == agent_id)
    if run_status is not None:
        filters.append(TestRun.status == run_status)

    total = session.exec(select(func.count()).select_from(TestRun).where(*filters)).one()
    runs = session.exec(
        select(TestRun)
        .where(*filters)
        .order_by(TestRun.created_at.desc(), TestRun.id)
        .offset(offset)
        .limit(limit)
    ).all()
    tests = {test.id: test for test in session.exec(select(AgentTest)).all()}
    agents = agent_lookup(session)
    items = []
    for run in runs:
        test = tests.get(run.test_id)
        if test is None:
            continue
        items.append(TestRunRead(**run_read_payload(run, test, agents.get(run.agent_id))))
    return TestRunList(items=items, total=total, limit=limit, offset=offset)


@router.post("/run", response_model=BatchRunResult)
def run_batch(payload: BatchRunRequest, session: WorkspaceSessionDep) -> BatchRunResult:
    started = datetime.now(UTC)
    filters = [AgentTest.enabled.is_(True)]
    if payload.agent_id is not None:
        filters.append(AgentTest.agent_id == payload.agent_id)
    if payload.type is not None:
        filters.append(AgentTest.type == payload.type)
    if payload.only_failing:
        filters.append(AgentTest.status != "passed")

    tests = session.exec(
        select(AgentTest).where(*filters).order_by(AgentTest.created_at.desc()).limit(50)
    ).all()

    runs: list[TestRunRead] = []
    agents = agent_lookup(session)
    options = {}
    for test in tests:
        if test.agent_id not in options:
            options[test.agent_id] = _run_options(session, test.agent_id, payload)
    budget_start = time.monotonic()
    for test in tests:
        agent = agents.get(test.agent_id)
        if agent is None:
            continue
        remaining = payload.max_duration_seconds - (time.monotonic() - budget_start)
        if remaining < 1:
            break
        run = evaluate_test(
            session,
            test,
            agent,
            options[test.agent_id].model_copy(
                update={"max_duration_seconds": max(1, int(remaining))},
            ),
        )
        runs.append(TestRunRead(**run_read_payload(run, test, agent)))

    took_ms = round((datetime.now(UTC) - started).total_seconds() * 1000, 2)
    passed = sum(1 for run in runs if run.status == "passed")
    return BatchRunResult(
        runs=runs,
        total=len(runs),
        passed=passed,
        failed=len(runs) - passed,
        took_ms=took_ms,
        skipped=len(tests) - len(runs),
    )


@router.get("/{test_id}", response_model=TestRead)
def get_test(test_id: str, session: WorkspaceSessionDep) -> TestRead:
    test = get_test_or_404(session, test_id)
    return TestRead(**test_payload(test, agent_lookup(session)))


@router.patch("/{test_id}", response_model=TestRead)
def update_test(test_id: str, payload: TestUpdate, session: WorkspaceSessionDep) -> TestRead:
    test = get_test_or_404(session, test_id)
    data = payload.model_dump(exclude_unset=True)
    expectations = data.get("turn_expectations", test.turn_expectations) or []
    scenario = data.get("scenario", test.scenario) or []
    _validate_expectations(expectations, len(clean_list(scenario)))
    for field, value in data.items():
        if field == "turn_expectations":
            test.turn_expectations = value or []
            continue
        if field == "tool_fixtures":
            test.tool_fixtures = value or {}
            continue
        if field in {"scenario", "success_criteria", "forbidden_phrases", "expected_tools"}:
            cleaned = clean_list(value)
            if field == "scenario" and not cleaned:
                raise HTTPException(status_code=422, detail="A test needs at least one caller turn")
            setattr(test, field, cleaned)
        elif isinstance(value, str):
            setattr(test, field, value.strip())
        else:
            setattr(test, field, value)
    test.updated_at = utcnow()
    session.add(test)
    session.commit()
    session.refresh(test)
    return TestRead(**test_payload(test, agent_lookup(session)))


@router.delete("/{test_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_test(test_id: str, session: WorkspaceSessionDep) -> Response:
    test = get_test_or_404(session, test_id)
    runs = session.exec(select(TestRun).where(TestRun.test_id == test_id)).all()
    for run in runs:
        session.delete(run)
    session.delete(test)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{test_id}/run", response_model=TestRunRead)
def run_test(
    test_id: str,
    session: WorkspaceSessionDep,
    payload: TestRunRequest | None = None,
) -> TestRunRead:
    test = get_test_or_404(session, test_id)
    if not test.enabled:
        raise HTTPException(status_code=409, detail=f"Test '{test.name}' is disabled")
    agent = get_agent_or_422(session, test.agent_id)
    options = _run_options(session, agent.id, payload or TestRunRequest())
    run = evaluate_test(session, test, agent, options)
    return TestRunRead(**run_read_payload(run, test, agent))


def _validate_expectations(expectations, count):
    for item in expectations:
        turn = item["turn"] if isinstance(item, dict) else item.turn
        if turn >= count:
            raise HTTPException(422, "A turn expectation refers to a missing scenario turn")


def _run_options(session, agent_id, options):
    from app.publication import AgentPublication, AgentRelease

    if options.target == "draft":
        if options.release_id:
            raise HTTPException(422, "A release ID requires the published target")
        return options
    release_id = options.release_id
    if release_id is None:
        pointer = session.get(AgentPublication, agent_id)
        if pointer is None:
            raise HTTPException(409, "Publish the agent before evaluating its published release")
        release_id = pointer.release_id
    release = session.get(AgentRelease, release_id)
    if release is None or release.agent_id != agent_id:
        raise HTTPException(404, "Published release not found for this agent")
    return options.model_copy(update={"release_id": release_id})


@router.get("/{test_id}/runs", response_model=TestRunList)
def list_test_runs(
    test_id: str,
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
) -> TestRunList:
    test = get_test_or_404(session, test_id)
    limit, offset = pagination
    total = session.exec(
        select(func.count()).select_from(TestRun).where(TestRun.test_id == test_id)
    ).one()
    runs = session.exec(
        select(TestRun)
        .where(TestRun.test_id == test_id)
        .order_by(TestRun.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    agent = session.get(Agent, test.agent_id)
    return TestRunList(
        items=[TestRunRead(**run_read_payload(run, test, agent)) for run in runs],
        total=total,
        limit=limit,
        offset=offset,
    )
