import hashlib
import json
import time
from typing import Any
from uuid import uuid4

from sqlmodel import Session

from app.evaluation_policy import EvaluationPolicy, evaluation_policy
from app.licensing.admission import LicenseAdmissionError
from app.models import Agent, AgentTest, TestRun, ToolCall, utcnow
from app.runtime import (
    RuntimeProviderError,
    RuntimeSessionError,
    end_session,
    process_message,
    start_session,
)
from app.schemas import RuntimeSessionCreate, TestRunRequest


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


def evaluate_test(
    session: Session, test: AgentTest, agent: Agent, options: TestRunRequest | None = None
) -> TestRun:
    options = options or TestRunRequest()
    # Batch runs commit between tests; expired ORM rows must be loaded before serialization.
    session.refresh(test)
    session.refresh(agent)
    frozen = test.model_dump(mode="json")
    frozen["execution_options"] = options.model_dump(mode="json")
    started_at = utcnow()
    started = time.perf_counter()
    transcript: list[dict[str, str]] = []
    triggered: list[str] = []
    replies: list[str] = []
    provider_error = ""
    runtime = None
    events = []
    digest = ""
    policy_token = evaluation_policy.set(
        EvaluationPolicy(
            fixtures=frozen["tool_fixtures"],
            deadline=time.monotonic() + options.max_duration_seconds,
        )
    )

    def check_budget():
        if time.perf_counter() - started >= options.max_duration_seconds:
            raise RuntimeSessionError("Evaluation duration budget exceeded")

    try:
        from app.publication import AgentPublication

        release_id = options.release_id
        if options.target == "published" and not release_id:
            pointer = session.get(AgentPublication, agent.id)
            if pointer is None:
                raise RuntimeSessionError(
                    "Publish this agent before evaluating a published release"
                )
            release_id = pointer.release_id
        if options.target == "draft" and release_id:
            raise RuntimeSessionError("A release ID requires the published evaluation target")
        runtime, conversation = start_session(
            session,
            agent,
            RuntimeSessionCreate(
                agent_id=agent.id,
                release_id=release_id,
                preview=True,
                user_name=f"Evaluation: {test.name}",
            ),
        )
        conversation.tags = [*conversation.tags, "evaluation"]
        session.add(conversation)
        session.commit()
        digest = hashlib.sha256(
            json.dumps(runtime.execution_snapshot, sort_keys=True).encode()
        ).hexdigest()
        for index, turn in enumerate(frozen["scenario"]):
            turn = turn.strip()
            if not turn:
                continue
            if runtime.status == "ended":
                break
            try:
                check_budget()
                result = process_message(
                    session, runtime, agent, turn, check_cancelled=check_budget
                )
            except (RuntimeProviderError, RuntimeSessionError) as exc:
                provider_error = str(exc)
                break
            tools = []
            for event in result.tool_calls:
                call = session.get(ToolCall, event.call_id) if event.call_id else None
                tools.append(
                    {**event.model_dump(mode="json"), "arguments": call.arguments if call else {}}
                )
            events.append(
                {
                    "turn": index,
                    "text": result.message.text,
                    "took_ms": result.took_ms,
                    "session_status": result.session_status,
                    "workflow_state": json.loads(json.dumps(runtime.workflow_state)),
                    "tools": tools,
                    "guardrails": [item.model_dump(mode="json") for item in result.guardrails],
                    "citations": [item.model_dump(mode="json") for item in result.citations],
                }
            )
            triggered.extend(event.name for event in result.tool_calls if event.status == "success")
            replies.append(result.message.text.strip())
        session.refresh(conversation)
        transcript = [
            {"role": item["role"], "text": item["text"]}
            for item in conversation.transcript
            if item["role"] in {"agent", "user", "tool"}
        ]

        combined = "\n".join(replies)
        checks: list[dict[str, Any]] = []

        responded = len(replies) == sum(1 for turn in frozen["scenario"] if turn.strip())
        checks.append(
            {
                "label": "Replied to every caller turn",
                "passed": responded,
                "detail": f"{len(replies)} replies for {len(frozen['scenario'])} caller turns",
            }
        )

        for criterion in frozen["success_criteria"]:
            passed, detail = _criterion_passes(criterion, combined)
            checks.append({"label": f"Criteria: {criterion}", "passed": passed, "detail": detail})

        for phrase in frozen["forbidden_phrases"]:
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

        for tool_name in frozen["expected_tools"]:
            used = tool_name in triggered
            checks.append(
                {
                    "label": f"Tool: {tool_name}",
                    "passed": used,
                    "detail": (
                        f"{tool_name} completed successfully using the evaluation adapter"
                        if used
                        else f"{tool_name} did not complete successfully in this scenario"
                    ),
                }
            )

        checks.extend(_turn_checks(frozen["turn_expectations"], events))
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
                    "label": "Runtime execution",
                    "passed": False,
                    "detail": provider_error[:240],
                }
            )
            score = round(passed_checks / len(checks) * 100, 1)
            status = "failed"

        completed_at = utcnow()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        run = TestRun(
            id=f"run_{uuid4().hex}",
            runtime_session_id=runtime.id,
            release_id=runtime.release_id,
            configuration_digest=digest,
            target=options.target,
            tool_mode="stubbed",
            test_snapshot=frozen,
            turn_events=events,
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
    except LicenseAdmissionError:
        # New execution is not licensed. Surface the stable admission error to
        # the caller instead of recording a generic failed run.
        session.rollback()
        raise
    except Exception:  # noqa: BLE001 - never expose upstream exception bodies or secrets
        session.rollback()
        completed_at = utcnow()
        run = TestRun(
            id=f"run_{uuid4().hex}",
            runtime_session_id=runtime.id if runtime else None,
            release_id=runtime.release_id if runtime else None,
            configuration_digest=digest,
            target=options.target,
            tool_mode="stubbed",
            test_snapshot=frozen,
            turn_events=events,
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
                    "detail": "Evaluation execution failed; check the selected configuration",
                }
            ],
            transcript=transcript,
            error="Evaluation execution failed; check the selected configuration",
            started_at=started_at,
            completed_at=completed_at,
            created_at=completed_at,
        )

    finally:
        try:
            if runtime is not None:
                end_session(session, runtime)
        except Exception:
            session.rollback()
            run.status = "failed"
            run.score = 0
            run.error = "Evaluation session finalization failed"
        finally:
            evaluation_policy.reset(policy_token)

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
        "runtime_session_id": run.runtime_session_id,
        "release_id": run.release_id,
        "configuration_digest": run.configuration_digest,
        "target": run.target,
        "tool_mode": run.tool_mode,
        "turn_events": run.turn_events,
        "test_id": run.test_id,
        "test_name": run.test_snapshot.get("name", test.name),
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


def _turn_checks(expectations, events):
    checks = []
    for expected in expectations:
        number = expected["turn"]
        event = next((item for item in events if item["turn"] == number), None)
        prefix = f"Turn {number + 1}"
        checks.append(
            {
                "label": f"{prefix}: completed",
                "passed": event is not None,
                "detail": "Turn completed" if event else "No completed reply for this turn",
            }
        )
        if event is None:
            continue
        for text in expected["text_contains"]:
            checks.append(
                {
                    "label": f"{prefix}: contains {text}",
                    "passed": text.casefold() in event["text"].casefold(),
                    "detail": "Case-insensitive literal response check",
                }
            )
        budget = expected["max_latency_ms"]
        if budget is not None:
            checks.append(
                {
                    "label": f"{prefix}: latency ≤ {budget} ms",
                    "passed": event["took_ms"] <= budget,
                    "detail": f"Text runtime: {event['took_ms']} ms; excludes speech",
                }
            )
        for tool in expected["tools"]:
            matches = [
                call
                for call in event["tools"]
                if call["name"] == tool["name"]
                and call["status"] == tool["status"]
                and (tool["arguments"] is None or call["arguments"] == tool["arguments"])
            ]
            checks.append(
                {
                    "label": f"{prefix}: tool {tool['name']}",
                    "passed": bool(matches),
                    "detail": "Checks name, status and exact arguments with stubbed execution",
                }
            )
    return checks
