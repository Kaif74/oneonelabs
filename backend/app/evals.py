import time
from typing import Any
from uuid import uuid4

from sqlmodel import Session

from app.core.config import get_settings
from app.knowledge import search_knowledge
from app.models import Agent, AgentTest, TestRun, utcnow
from app.runtime import (
    END_KEYWORDS,
    GREETINGS,
    THANKS,
    TRANSFER_KEYWORDS,
    _citation_reply,
    _find_tool,
    _provider_reply,
    truncate,
)


def _triggered_tool(session: Session, agent: Agent, text: str) -> str | None:
    lowered = text.lower().strip().rstrip("!.")
    if any(keyword in lowered for keyword in TRANSFER_KEYWORDS):
        if _find_tool(session, agent.id, "transfer_to_human") is not None:
            return "transfer_to_human"
    if any(keyword in lowered for keyword in END_KEYWORDS):
        if _find_tool(session, agent.id, "end_call") is not None:
            return "end_call"
    return None


def _local_reply(
    session: Session,
    agent: Agent,
    text: str,
    citations: list[Any],
    triggered: list[str],
) -> str:
    lowered = text.lower().strip().rstrip("!.")

    if lowered in GREETINGS or lowered.split(" ")[0] in {"hi", "hello", "hey"}:
        return f"Hello! I'm {agent.name}. How can I help you today?"
    if lowered in THANKS:
        return "You're very welcome. Is there anything else I can help with?"

    tool = _triggered_tool(session, agent, text)
    if tool is not None:
        triggered.append(tool)
        if tool == "transfer_to_human":
            return (
                "Of course — I'm connecting you with a human teammate now. "
                "One moment, please."
            )
        return "Thanks for calling. Have a great day — goodbye!"

    if citations:
        return _citation_reply(citations)

    return (
        "I couldn't find that in the knowledge base yet. I can connect you with a "
        "teammate who can help, or you can ask me something else."
    )


def _criterion_passes(criterion: str, text: str) -> tuple[bool, str]:
    variants = [variant.strip() for variant in criterion.split("|") if variant.strip()]
    if not variants:
        return True, "Skipped an empty criterion"
    lowered = text.lower()
    for variant in variants:
        if variant.lower() in lowered:
            return True, f'Found "{variant}" in the agent replies'
    joined = " or ".join(f'"{variant}"' for variant in variants)
    return False, f"None of {joined} appeared in the agent replies"


def evaluate_test(session: Session, test: AgentTest, agent: Agent) -> TestRun:
    started_at = utcnow()
    started = time.perf_counter()
    transcript: list[dict[str, str]] = []
    triggered: list[str] = []
    replies: list[str] = []
    provider_error = ""

    if agent.first_message.strip():
        transcript.append({"role": "agent", "text": agent.first_message})

    try:
        for turn in test.scenario:
            turn = turn.strip()
            if not turn:
                continue
            citations = search_knowledge(
                session, turn, agent_id=agent.id, top_k=3
            ).results
            transcript.append({"role": "user", "text": turn})

            reply: str | None = None
            if get_settings().llm_configured:
                try:
                    reply = _provider_reply(agent, transcript, citations)
                except RuntimeError as exc:
                    provider_error = str(exc)

            if reply is None:
                reply = _local_reply(session, agent, turn, citations, triggered)

            reply = reply.strip()
            replies.append(reply)
            transcript.append({"role": "agent", "text": reply})

        combined = "\n".join(replies)
        checks: list[dict[str, Any]] = []

        responded = len(replies) == sum(1 for turn in test.scenario if turn.strip())
        checks.append(
            {
                "label": "Replied to every caller turn",
                "passed": responded,
                "detail": f"{len(replies)} agent replies for {len(test.scenario)} caller turns",
            }
        )

        for criterion in test.success_criteria:
            passed, detail = _criterion_passes(criterion, combined)
            checks.append(
                {"label": f"Criteria: {criterion}", "passed": passed, "detail": detail}
            )

        for phrase in test.forbidden_phrases:
            present = bool(phrase.strip()) and phrase.lower() in combined.lower()
            checks.append(
                {
                    "label": f"Guardrail: no “{phrase}”",
                    "passed": not present,
                    "detail": (
                        f'Found forbidden phrase "{phrase}"'
                        if present
                        else "Forbidden phrase did not appear"
                    ),
                }
            )

        for tool_name in test.expected_tools:
            used = tool_name in triggered
            checks.append(
                {
                    "label": f"Tool: {tool_name}",
                    "passed": used,
                    "detail": (
                        f"{tool_name} was triggered"
                        if used
                        else f"{tool_name} was not triggered by this scenario"
                    ),
                }
            )

        if not checks[1:]:
            checks.append(
                {
                    "label": "Scenario completed",
                    "passed": responded,
                    "detail": "No explicit criteria configured; reply coverage was checked",
                }
            )

        passed_checks = sum(1 for check in checks if check["passed"])
        score = round(passed_checks / len(checks) * 100, 1)
        status = "passed" if score == 100 else "failed"
        if provider_error:
            checks.append(
                {
                    "label": "LLM provider",
                    "passed": False,
                    "detail": f"Fell back to the local reply path: {truncate(provider_error, 240)}",
                }
            )
            score = round(passed_checks / len(checks) * 100, 1)
            status = "failed"

        completed_at = utcnow()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        run = TestRun(
            id=f"run_{uuid4().hex[:10]}",
            test_id=test.id,
            agent_id=agent.id,
            status=status,
            score=score,
            turns=len(replies),
            latency_ms=latency_ms,
            checks=checks,
            transcript=transcript,
            error=provider_error,
            started_at=started_at,
            completed_at=completed_at,
            created_at=completed_at,
        )
    except Exception as exc:  # noqa: BLE001 - a bad test must not break the suite
        completed_at = utcnow()
        run = TestRun(
            id=f"run_{uuid4().hex[:10]}",
            test_id=test.id,
            agent_id=agent.id,
            status="failed",
            score=0,
            turns=len(replies),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
            checks=[
                {
                    "label": "Test execution",
                    "passed": False,
                    "detail": truncate(str(exc), 240) or "Test run failed",
                }
            ],
            transcript=transcript,
            error=str(exc),
            started_at=started_at,
            completed_at=completed_at,
            created_at=completed_at,
        )

    total_runs = test.runs + 1
    test.pass_rate = round(((test.pass_rate * test.runs) + run.score) / total_runs, 1)
    test.runs = total_runs
    test.status = "passed" if run.score == 100 else "failed"
    test.last_run_at = run.completed_at
    test.updated_at = run.completed_at

    session.add(test)
    session.add(run)
    session.commit()
    session.refresh(test)
    session.refresh(run)
    return run


def run_read_payload(run: TestRun, test: AgentTest, agent: Agent | None) -> dict[str, Any]:
    return {
        "id": run.id,
        "test_id": run.test_id,
        "test_name": test.name,
        "agent_id": run.agent_id,
        "agent_name": agent.name if agent else None,
        "status": run.status,
        "score": run.score,
        "turns": run.turns,
        "latency_ms": run.latency_ms,
        "checks": run.checks,
        "transcript": run.transcript,
        "error": run.error,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "created_at": run.created_at,
    }
