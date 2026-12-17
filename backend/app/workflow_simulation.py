"""Bounded routing-only simulation: saved graphs in, redacted structural trace out."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator

from app.models import AgentWorkflow
from app.workflow_engine import (
    ToolResultCondition,
    WorkflowContractError,
    WorkflowValidationError,
    _config_text,
    _node_completion,
    advance_state,
    assert_workflow_executable,
    initial_state,
    observe_workflow_edges,
    parse_workflow_payload,
    prepare_turn,
)

MAX_SIMULATION_BODY = 48 * 1024
MAX_TURNS = 8
MAX_OUTCOMES = 6
MAX_NODES = 128
MAX_EDGES = 256
MAX_GRAPH_BYTES = 256 * 1024

_SAFE_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_LONG_DIGITS = re.compile(r"\d{8,}")
_WAITING = frozenset(
    {"awaiting_caller", "awaiting_tool", "completion_not_satisfied", "no_matching_branch"}
)
_LIMITS = frozenset({"turn_automatic_transition_limit", "session_transition_limit"})

ToolName = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]
FieldPath = Annotated[
    str,
    Field(max_length=100, pattern=r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){0,3}$"),
]
Scalar = (
    Annotated[str, Field(max_length=240)]
    | StrictBool
    | Annotated[int, Field(ge=-(10**12), le=10**12)]
    | Annotated[float, Field(ge=-(10**12), le=10**12, allow_inf_nan=False)]
    | None
)
FixtureResult = Scalar | Annotated[dict[FieldPath, Scalar], Field(max_length=12)]


class SimulationError(ValueError):
    """Fixed client-safe diagnostic; do not pass engine exceptions or input text through."""


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SavedDraft(_StrictRequest):
    kind: Literal["saved_draft"]


class PublishedRelease(_StrictRequest):
    kind: Literal["published_release"]
    release_id: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class ToolFixture(_StrictRequest):
    tool: ToolName
    status: Literal["success", "error"]
    result: FixtureResult = None

    @model_validator(mode="after")
    def disallow_overlapping_paths(self) -> ToolFixture:
        if isinstance(self.result, dict):
            for path in self.result:
                parts = path.split(".")
                if any(".".join(parts[:i]) in self.result for i in range(1, len(parts))):
                    raise ValueError("Fixture paths cannot contain both a parent and its child")
        return self

    def event(self, call_id: int) -> dict[str, Any]:
        result = self.result
        if isinstance(result, dict):
            nested: dict[str, Any] = {}
            for path, value in result.items():
                cursor = nested
                *parents, key = path.split(".")
                for segment in parents:
                    cursor = cursor.setdefault(segment, {})
                cursor[key] = value
            result = nested
        return {"name": self.tool, "status": self.status, "result": result, "call_id": call_id}


class SimulationTurn(_StrictRequest):
    caller_text: Annotated[str, Field(max_length=500)]
    tool_outcomes: list[ToolFixture] = Field(default_factory=list, max_length=MAX_OUTCOMES)


SimulationSource = Annotated[SavedDraft | PublishedRelease, Field(discriminator="kind")]


class SimulationRequest(_StrictRequest):
    source: SimulationSource
    turns: list[SimulationTurn] = Field(min_length=1, max_length=MAX_TURNS)


class TraceEdge(BaseModel):
    turn: int
    edge_id: str
    from_node_id: str
    to_node_id: str
    reason: Literal["default", "always", "caller_text", "tool_result"]
    required_tool_status: Literal["success", "error"] | None
    automatic: bool


class TraceTurn(BaseModel):
    turn: int
    start_node_id: str | None
    active_node_id: str | None
    end_node_id: str | None
    waiting_reason: str | None


class SimulationResult(BaseModel):
    source: Literal["saved_draft", "published_release"]
    release_id: str | None
    workflow_digest: str
    schema_version: Literal[2] = 2
    status: Literal["end_reached", "input_exhausted", "transition_limit"]
    limit_reason: str | None
    final_node_id: str | None
    turns: list[TraceTurn]
    transitions: list[TraceEdge]


def _trace_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if _SAFE_IDENTIFIER.fullmatch(value) and not _LONG_DIGITS.search(value):
        return value
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
    # ':' is excluded from the raw identifier allowlist, avoiding raw/hash collisions.
    return f"opaque:{digest[:24]}"


def _graph_digest(workflow: AgentWorkflow) -> str:
    if not isinstance(workflow.nodes, list) or not isinstance(workflow.edges, list):
        raise SimulationError("The saved workflow cannot be simulated")
    if workflow.schema_version != 2 or not workflow.nodes:
        raise SimulationError("A nonempty saved version 2 workflow is required")
    if len(workflow.nodes) > MAX_NODES or len(workflow.edges) > MAX_EDGES:
        raise SimulationError("The saved workflow exceeds simulation graph limits")
    try:
        encoded = json.dumps(
            {"schema_version": 2, "nodes": workflow.nodes, "edges": workflow.edges},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise SimulationError("The saved workflow cannot be simulated") from exc
    if len(encoded) > MAX_GRAPH_BYTES:
        raise SimulationError("The saved workflow exceeds simulation graph limits")
    return hashlib.sha256(encoded).hexdigest()


def _allowed_fixture_tools(workflow: AgentWorkflow) -> set[str]:
    try:
        # Enforce the same structural admission as live workflows. No provider
        # availability is inferred or queried: this evaluation uses fixtures.
        assert_workflow_executable(workflow.nodes, workflow.edges, schema_version=2)
        nodes, edges = parse_workflow_payload(workflow.nodes, workflow.edges)
        completions = [_node_completion(node) for node in nodes]
        # The runtime synthesizes this condition even for a configured Tool
        # without an explicit completion. Check its name bounds before running.
        names = {
            ToolResultCondition(type="tool_result", tool=_config_text(node, "tool", "name")).tool
            for node in nodes
            if node.kind == "tool"
        }
    except (WorkflowContractError, WorkflowValidationError, ValidationError):
        raise SimulationError("The saved workflow has invalid routing data") from None
    names.update(
        condition.tool
        for condition in [*completions, *(edge.condition for edge in edges)]
        if isinstance(condition, ToolResultCondition)
    )
    return names - {""}


def simulate_routing(
    workflow: AgentWorkflow, request: SimulationRequest, *, selected_release_id: str | None
) -> SimulationResult:
    digest = _graph_digest(workflow)
    allowed = _allowed_fixture_tools(workflow)
    if any(event.tool not in allowed for turn in request.turns for event in turn.tool_outcomes):
        raise SimulationError("A fixture tool is not referenced by the selected workflow")

    state = initial_state(workflow)
    turns = []
    status: Literal["end_reached", "input_exhausted", "transition_limit"] = "input_exhausted"
    limit_reason = None
    with observe_workflow_edges() as edges:
        for index, turn in enumerate(request.turns, 1):
            start = state.get("node_id")
            prepared = prepare_turn(workflow, state, turn.caller_text)
            state = prepared.state
            active = state.get("active_node_id")
            if not prepared.terminal and not state.get("limit_reached"):
                events = [
                    outcome.event((index - 1) * MAX_OUTCOMES + number)
                    for number, outcome in enumerate(turn.tool_outcomes, 1)
                ]
                state = advance_state(workflow, state, turn.caller_text, tool_events=events)
            waiting = state.get("waiting_reason")
            turns.append(
                TraceTurn(
                    turn=index,
                    start_node_id=_trace_id(start),
                    active_node_id=_trace_id(active),
                    end_node_id=_trace_id(state.get("node_id")),
                    waiting_reason=waiting if waiting in _WAITING else None,
                )
            )
            if state.get("limit_reached") in _LIMITS:
                status = "transition_limit"
                limit_reason = state["limit_reached"]
                break
            if prepared.terminal or state.get("ended"):
                status = "end_reached"
                break

    return SimulationResult(
        source=request.source.kind,
        release_id=selected_release_id,
        workflow_digest=digest,
        status=status,
        limit_reason=limit_reason,
        final_node_id=_trace_id(state.get("node_id")),
        turns=turns,
        transitions=[
            TraceEdge(
                turn=edge.turn,
                edge_id=_trace_id(edge.edge_id) or "",
                from_node_id=_trace_id(edge.source) or "",
                to_node_id=_trace_id(edge.target) or "",
                reason=edge.condition_type,
                required_tool_status=edge.tool_status,
                automatic=edge.automatic,
            )
            for edge in edges
        ],
    )
