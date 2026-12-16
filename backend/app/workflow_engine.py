"""Deterministic workflow guidance and validated transitions for the runtime.

Workflow graphs are stored as JSON documents from the editor. Version 1 graphs
keep the original turn-by-turn behaviour so pinned releases and active sessions
remain stable. Version 2 graphs use a typed condition contract:

* agent/transfer steps advance after their completion condition passes;
* tool steps advance from the actual current-turn tool event;
* logic/trigger steps auto-advance through explicit edge conditions;
* an unconditional edge is the fallback, evaluated after conditioned edges.

Conditions are small data structures, never code. Evaluation is bounded and
missing fields, type mismatches and unmatched branches never raise into the
provider loop; they leave the step waiting with diagnostic state.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from sqlmodel import Session, select

from app.execution_config import current_config
from app.models import AgentWorkflow, Tool

_MAX_VISITED = 100
_MAX_TRANSITIONS = 200
_MAX_AUTOMATIC_TRANSITIONS_PER_TURN = 25
_MAX_TRANSITION_EVIDENCE = 50
_MAX_CONDITION_VALUE = 500
_MAX_FIELD_PATH = 200
_DEFAULT_LABELS = {"default", "else", "fallback", "otherwise", "*"}
_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"

CallerTextOperator = Literal["contains", "equals", "starts_with", "ends_with"]
ToolValueOperator = Literal[
    "equals",
    "not_equals",
    "contains",
    "greater_than",
    "greater_or_equal",
    "less_than",
    "less_or_equal",
    "exists",
]
ToolStatus = Literal["success", "error"]


class CallerTextCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["caller_text"]
    operator: CallerTextOperator = "contains"
    value: str = Field(min_length=1, max_length=_MAX_CONDITION_VALUE)
    case_sensitive: bool = False


class ToolResultCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["tool_result"]
    tool: str = Field(min_length=1, max_length=64)
    status: ToolStatus | None = None
    field: str | None = Field(default=None, max_length=_MAX_FIELD_PATH)
    operator: ToolValueOperator = "equals"
    value: Any = None

    @field_validator("value")
    @classmethod
    def _scalar_value(cls, value: Any) -> Any:
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError("value must be a string, number, boolean or null")
        if isinstance(value, str) and len(value) > _MAX_CONDITION_VALUE:
            raise ValueError(f"value must be at most {_MAX_CONDITION_VALUE} characters")
        return value


class AlwaysCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["always"]


WorkflowCondition = Annotated[
    CallerTextCondition | ToolResultCondition | AlwaysCondition,
    Field(discriminator="type"),
]
_CONDITION_ADAPTER = TypeAdapter(WorkflowCondition)


class WorkflowNodeModel(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1, max_length=64)
    kind: Literal["trigger", "agent", "tool", "logic", "transfer", "end"]
    title: str = Field(default="", max_length=240)
    subtitle: str = Field(default="", max_length=240)
    x: float = 0
    y: float = 0
    config: dict[str, Any] = Field(default_factory=dict)


class WorkflowEdgeModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    id: str = Field(min_length=1, max_length=64)
    from_: str = Field(alias="from", min_length=1, max_length=64)
    to: str = Field(min_length=1, max_length=64)
    label: str = Field(default="", max_length=120)
    priority: int = Field(default=0, ge=-100, le=100)
    condition: WorkflowCondition | None = None


class WorkflowValidationIssue(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str
    node_id: str | None = None
    edge_id: str | None = None


class WorkflowContractError(ValueError):
    """The payload is not a valid typed workflow document."""

    def __init__(self, issues: list[WorkflowValidationIssue]):
        self.issues = issues
        super().__init__("; ".join(issue.message for issue in issues))


class WorkflowValidationError(ValueError):
    """The graph is structurally readable but not executable as configured."""

    def __init__(self, issues: list[WorkflowValidationIssue]):
        self.issues = issues
        super().__init__("; ".join(issue.message for issue in issues if issue.severity == "error"))


@dataclass
class WorkflowTurn:
    guidance: str
    state: dict[str, Any]
    terminal: bool
    resolve_closing_after_tools: bool = False


@dataclass
class ConditionEvaluation:
    passed: bool
    reason: str
    tool_call_id: int | None = None
    tool_name: str | None = None
    matched: WorkflowCondition | None = None


def load_workflow(session: Session, agent_id: str) -> AgentWorkflow | None:
    config = current_config.get()
    if config is not None:
        item = config.get("workflow")
        return AgentWorkflow(**item) if item and item["nodes"] else None
    workflow = session.exec(select(AgentWorkflow).where(AgentWorkflow.agent_id == agent_id)).first()
    if workflow is None or not workflow.nodes:
        return None
    return workflow


def workflow_version(workflow: AgentWorkflow) -> int:
    try:
        value = int(getattr(workflow, "schema_version", 1) or 1)
    except (TypeError, ValueError):
        return 1
    return value if value >= 1 else 1


def available_tool_names(session: Session, agent_id: str) -> set[str]:
    tools = session.exec(select(Tool).where(Tool.status != "disabled")).all()
    return {
        tool.name
        for tool in tools
        if not tool.agent_ids or agent_id in tool.agent_ids
    }


def _config(node: dict[str, Any] | WorkflowNodeModel) -> dict[str, Any]:
    value = node.config if isinstance(node, WorkflowNodeModel) else node.get("config")
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _config_text(node: dict[str, Any] | WorkflowNodeModel, *keys: str) -> str:
    config = _config(node)
    for key in keys:
        text = _text(config.get(key))
        if text:
            return text
    return ""


def _parse_condition(
    raw: Any, *, node_id: str | None = None, edge_id: str | None = None, label: str = "condition"
) -> WorkflowCondition | None:
    if raw is None:
        return None
    try:
        return _CONDITION_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise WorkflowContractError(
            [
                WorkflowValidationIssue(
                    severity="error",
                    code="invalid_condition",
                    message=f"{label} is invalid: {detail}",
                    node_id=node_id,
                    edge_id=edge_id,
                )
            ]
        ) from exc


def parse_workflow_payload(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> tuple[list[WorkflowNodeModel], list[WorkflowEdgeModel]]:
    issues: list[WorkflowValidationIssue] = []
    parsed_nodes: list[WorkflowNodeModel] = []
    for index, raw in enumerate(nodes):
        try:
            node = WorkflowNodeModel.model_validate(raw)
        except ValidationError as exc:
            issues.append(
                WorkflowValidationIssue(
                    severity="error",
                    code="invalid_node",
                    message=f"Node {index + 1} is invalid: {exc.errors()[0]['msg']}",
                )
            )
            continue
        try:
            if "completion" in node.config:
                _parse_condition(
                    node.config["completion"],
                    node_id=node.id,
                    label=f"Node '{node.id}' completion",
                )
        except WorkflowContractError as exc:
            issues.extend(exc.issues)
            continue
        parsed_nodes.append(node)

    parsed_edges: list[WorkflowEdgeModel] = []
    for index, raw in enumerate(edges):
        try:
            edge = WorkflowEdgeModel.model_validate(raw)
        except ValidationError as exc:
            issues.append(
                WorkflowValidationIssue(
                    severity="error",
                    code="invalid_edge",
                    message=f"Edge {index + 1} is invalid: {exc.errors()[0]['msg']}",
                )
            )
            continue
        parsed_edges.append(edge)

    if issues:
        raise WorkflowContractError(issues)
    return parsed_nodes, parsed_edges


def normalize_workflow_payload(
    nodes: list[dict[str, Any]], edges: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    parsed_nodes, parsed_edges = parse_workflow_payload(nodes, edges)
    return (
        [node.model_dump(mode="json") for node in parsed_nodes],
        [edge.model_dump(mode="json", by_alias=True) for edge in parsed_edges],
    )


def _node_completion(node: WorkflowNodeModel) -> WorkflowCondition | None:
    return _parse_condition(
        _config(node).get("completion"),
        node_id=node.id,
        label=f"Node '{node.id}' completion",
    )


def _default_completion(node: WorkflowNodeModel) -> WorkflowCondition:
    if node.kind == "tool":
        tool_name = _config_text(node, "tool", "name")
        return ToolResultCondition(type="tool_result", tool=tool_name, status="success")
    return AlwaysCondition(type="always")


def _condition_description(condition: WorkflowCondition) -> str:
    if isinstance(condition, CallerTextCondition):
        return f'caller text {condition.operator.replace("_", " ")} "{condition.value}"'
    if isinstance(condition, ToolResultCondition):
        parts = [f"tool {condition.tool}"]
        if condition.status:
            parts.append(f"status {condition.status}")
        if condition.field:
            parts.append(f"field {condition.field}")
        parts.append(condition.operator.replace("_", " "))
        if condition.operator != "exists":
            parts.append(repr(condition.value))
        return " ".join(parts)
    return "always"


def _node_instruction(node: WorkflowNodeModel) -> str:
    title = _text(node.title)
    subtitle = _text(node.subtitle)
    parts: list[str] = []
    if title:
        parts.append(title)
    if subtitle:
        parts.append(subtitle)

    if node.kind == "agent":
        instruction = _config_text(node, "instructions", "prompt", "message", "description")
        if instruction:
            parts.append(instruction)
    elif node.kind == "tool":
        tool_name = _config_text(node, "tool", "name") or title
        parts.append(f"Use the {tool_name} tool when it is needed for this step.")
        completion = _node_completion(node) or _default_completion(node)
        if isinstance(completion, AlwaysCondition):
            parts.append(f"Complete this step only after {tool_name} runs in this turn.")
        else:
            parts.append(f"Complete this step only when {_condition_description(completion)}.")
    elif node.kind == "logic":
        condition = _config_text(node, "condition", "intents", "required")
        parts.append("Decision point. Follow the branch that matches the caller's intent.")
        if condition:
            parts.append(f"Branch on: {condition}.")
    elif node.kind == "transfer":
        department = _config_text(node, "department", "target", "number")
        if department:
            parts.append(f"Transfer the caller to {department}.")
        else:
            parts.append("Transfer the caller to a human teammate.")
    elif node.kind == "end":
        message = _config_text(node, "message", "instructions", "prompt")
        if message:
            parts.append(message)
        parts.append("Close the conversation politely after this reply.")
    elif node.kind == "trigger":
        message = _config_text(node, "message", "instructions", "prompt")
        if message:
            parts.append(message)
    return " ".join(parts).strip()


def _entry_node(nodes: list[WorkflowNodeModel]) -> WorkflowNodeModel | None:
    for node in nodes:
        if node.kind == "trigger":
            return node
    return nodes[0] if nodes else None


def _edge_sort_key(edge: WorkflowEdgeModel, index: int) -> tuple[int, int, int]:
    # Within a priority, conditioned edges win over an unconditional fallback.
    unconditional = (
        1 if edge.condition is None or isinstance(edge.condition, AlwaysCondition) else 0
    )
    return (edge.priority, unconditional, index)


def _event_value(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, dict):
        return event.get(name, default)
    return getattr(event, name, default)


def _resolve_field(value: Any, field: str | None) -> tuple[bool, Any]:
    if not field:
        return True, value
    current = value
    for part in field.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def _same_type(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool)
    if isinstance(left, (int, float)) or isinstance(right, (int, float)):
        return (
            isinstance(left, (int, float))
            and not isinstance(left, bool)
            and isinstance(right, (int, float))
            and not isinstance(right, bool)
        )
    return type(left) is type(right)


def _typed_equals(actual: Any, expected: Any) -> bool:
    if actual is None or expected is None:
        return actual is None and expected is None
    if not _same_type(actual, expected):
        return False
    return actual == expected


def _tool_condition(
    condition: ToolResultCondition,
    tool_events: list[Any],
) -> ConditionEvaluation:
    matches = [
        event
        for event in tool_events
        if str(_event_value(event, "name", "")) == condition.tool
    ]
    if not matches:
        return ConditionEvaluation(
            passed=False,
            reason=f"no current-turn call to tool '{condition.tool}'",
            tool_name=condition.tool,
        )
    event = matches[-1]
    call_id = _event_value(event, "call_id")
    status = str(_event_value(event, "status", ""))
    if condition.status is not None and status != condition.status:
        return ConditionEvaluation(
            passed=False,
            reason=f"tool '{condition.tool}' status was {status or 'unknown'}",
            tool_call_id=call_id if isinstance(call_id, int) else None,
            tool_name=condition.tool,
        )
    if (
        condition.field is None
        and condition.operator == "equals"
        and condition.value is None
    ):
        return ConditionEvaluation(
            passed=True,
            reason=f"tool '{condition.tool}' status was {status or 'unknown'}",
            tool_call_id=call_id if isinstance(call_id, int) else None,
            tool_name=condition.tool,
        )

    result = _event_value(event, "result")
    present, actual = _resolve_field(result, condition.field)
    if condition.operator == "exists":
        passed = present
        reason = (
            f"field '{condition.field}' exists"
            if passed and condition.field
            else f"field '{condition.field}' is missing"
            if condition.field
            else "tool result exists"
            if passed
            else "tool result is missing"
        )
    elif not present:
        passed = False
        reason = f"field '{condition.field}' is missing"
    else:
        passed = _compare(actual, condition.operator, condition.value)
        reason = (
            f"field '{condition.field}' {condition.operator.replace('_', ' ')} "
            f"{condition.value!r} was {'true' if passed else 'false'}"
            if condition.field
            else f"tool result {condition.operator.replace('_', ' ')} "
            f"{condition.value!r} was {'true' if passed else 'false'}"
        )
    return ConditionEvaluation(
        passed=passed,
        reason=reason,
        tool_call_id=call_id if isinstance(call_id, int) else None,
        tool_name=condition.tool,
    )


def _compare(actual: Any, operator: ToolValueOperator, expected: Any) -> bool:
    if operator == "equals":
        return _typed_equals(actual, expected)
    if operator == "not_equals":
        return _same_type(actual, expected) and not _typed_equals(actual, expected)
    if operator == "contains":
        if isinstance(actual, str) and isinstance(expected, str):
            return expected in actual
        if isinstance(actual, list):
            return any(_typed_equals(item, expected) for item in actual)
        if isinstance(actual, dict) and isinstance(expected, str):
            return expected in actual
        return False
    if operator in {"greater_than", "greater_or_equal", "less_than", "less_or_equal"}:
        if not _same_type(actual, expected) or not isinstance(actual, (int, float)):
            return False
        if isinstance(actual, bool) or isinstance(expected, bool):
            return False
        if operator == "greater_than":
            return actual > expected
        if operator == "greater_or_equal":
            return actual >= expected
        if operator == "less_than":
            return actual < expected
        return actual <= expected
    return False


def evaluate_condition(
    condition: WorkflowCondition,
    *,
    user_text: str,
    tool_events: list[Any],
) -> ConditionEvaluation:
    if isinstance(condition, AlwaysCondition):
        return ConditionEvaluation(passed=True, reason="always", matched=condition)
    if isinstance(condition, CallerTextCondition):
        haystack = user_text if condition.case_sensitive else user_text.casefold()
        needle = condition.value if condition.case_sensitive else condition.value.casefold()
        if condition.operator == "equals":
            passed = haystack.strip() == needle.strip()
        elif condition.operator == "starts_with":
            passed = haystack.lstrip().startswith(needle)
        elif condition.operator == "ends_with":
            passed = haystack.rstrip().endswith(needle)
        else:
            passed = needle in haystack
        return ConditionEvaluation(
            passed=passed,
            reason=f"caller text {condition.operator.replace('_', ' ')} {condition.value!r}",
            matched=condition,
        )
    result = _tool_condition(condition, tool_events)
    result.matched = condition
    return result


def _outgoing(
    edges: list[WorkflowEdgeModel], node_id: str
) -> list[tuple[int, WorkflowEdgeModel]]:
    outgoing = [
        (index, edge) for index, edge in enumerate(edges) if edge.from_ == node_id
    ]
    return sorted(outgoing, key=lambda item: _edge_sort_key(item[1], item[0]))


def _choose_edge(
    edges: list[WorkflowEdgeModel],
    node_id: str,
    *,
    user_text: str,
    tool_events: list[Any],
) -> tuple[WorkflowEdgeModel | None, ConditionEvaluation | None]:
    for _, edge in _outgoing(edges, node_id):
        condition = edge.condition or AlwaysCondition(type="always")
        evaluation = evaluate_condition(condition, user_text=user_text, tool_events=tool_events)
        if evaluation.passed:
            return edge, evaluation
    return None, None


def _transition_depends_on_tools(
    node: WorkflowNodeModel,
    nodes: dict[str, WorkflowNodeModel],
    edges: list[WorkflowEdgeModel],
) -> bool:
    if node.kind == "tool":
        return True
    if node.kind == "end":
        return False
    pending = [node.id]
    visited: set[str] = set()
    while pending:
        node_id = pending.pop()
        if node_id in visited:
            continue
        visited.add(node_id)
        for _, edge in _outgoing(edges, node_id):
            if isinstance(edge.condition, ToolResultCondition):
                return True
            target = nodes.get(edge.to)
            if target is not None and target.kind in {"trigger", "logic"}:
                pending.append(target.id)
    return False


@dataclass(frozen=True)
class ObservedWorkflowEdge:
    turn: int
    edge_id: str
    source: str
    target: str
    condition_type: Literal["default", "always", "caller_text", "tool_result"]
    tool_status: Literal["success", "error"] | None
    automatic: bool


_edge_observer: ContextVar[list[ObservedWorkflowEdge] | None] = ContextVar(
    "workflow_edge_observer", default=None
)


@contextmanager
def observe_workflow_edges() -> Iterator[list[ObservedWorkflowEdge]]:
    """Capture exact v2 edge IDs without altering ordinary runtime state or evidence."""
    observed: list[ObservedWorkflowEdge] = []
    token = _edge_observer.set(observed)
    try:
        yield observed
    finally:
        _edge_observer.reset(token)


def _append_transition(
    state: dict[str, Any],
    *,
    source: str,
    target: str,
    reason: str,
    turn: int,
    tool_call_id: int | None,
    condition: WorkflowCondition | None,
    automatic: bool,
    edge: WorkflowEdgeModel,
) -> bool:
    total = int(state.get("transition_count") or 0)
    if total >= _MAX_TRANSITIONS:
        state["limit_reached"] = "session_transition_limit"
        state["limit_detail"] = (
            f"Stopped after {_MAX_TRANSITIONS} workflow transitions in this session."
        )
        return False
    turn_automatic = int(state.get("turn_automatic_count") or 0)
    if automatic and turn_automatic >= _MAX_AUTOMATIC_TRANSITIONS_PER_TURN:
        state["limit_reached"] = "turn_automatic_transition_limit"
        state["limit_detail"] = (
            "Stopped after "
            f"{_MAX_AUTOMATIC_TRANSITIONS_PER_TURN} automatic workflow transitions in one turn."
        )
        return False

    state["transition_count"] = total + 1
    if automatic:
        state["turn_automatic_count"] = int(state.get("turn_automatic_count") or 0) + 1
    evidence = {
        "turn": turn,
        "from": source,
        "to": target,
        "reason": reason,
        "automatic": automatic,
        "tool_call_id": tool_call_id,
        "condition": condition.model_dump(mode="json") if condition is not None else None,
    }
    transitions = list(state.get("transitions") or [])
    transitions.append(evidence)
    state["transitions"] = transitions[-_MAX_TRANSITION_EVIDENCE:]
    state["node_id"] = target
    visited = list(state.get("visited") or [])
    visited.append(target)
    state["visited"] = visited[-_MAX_VISITED:]
    state["waiting_reason"] = ""
    state["last_transition"] = evidence
    observed = _edge_observer.get()
    if observed is not None:
        observed.append(
            ObservedWorkflowEdge(
                turn=turn,
                edge_id=edge.id,
                source=source,
                target=target,
                condition_type=edge.condition.type if edge.condition is not None else "default",
                tool_status=(
                    edge.condition.status
                    if isinstance(edge.condition, ToolResultCondition)
                    else None
                ),
                automatic=automatic,
            )
        )
    return True


def _auto_resolve(
    nodes: dict[str, WorkflowNodeModel],
    edges: list[WorkflowEdgeModel],
    state: dict[str, Any],
    *,
    user_text: str,
    tool_events: list[Any],
    turn: int,
) -> None:
    while True:
        node = nodes.get(str(state.get("node_id") or ""))
        if node is None or node.kind not in {"trigger", "logic"}:
            return
        edge, evaluation = _choose_edge(
            edges, node.id, user_text=user_text, tool_events=tool_events
        )
        if edge is None:
            state["waiting_reason"] = "no_matching_branch"
            state["last_waiting"] = {
                "node_id": node.id,
                "reason": "no_matching_branch",
                "turn": turn,
            }
            return
        if not _append_transition(
            state,
            source=node.id,
            target=edge.to,
            reason="automatic",
            turn=turn,
            tool_call_id=evaluation.tool_call_id if evaluation else None,
            condition=evaluation.matched if evaluation else None,
            automatic=True,
            edge=edge,
        ):
            return


def initial_state(workflow: AgentWorkflow) -> dict[str, Any]:
    if workflow_version(workflow) >= 2:
        nodes = [
            WorkflowNodeModel.model_validate(node)
            for node in workflow.nodes
            if node.get("id")
        ]
        entry = _entry_node(nodes)
        if entry is None:
            return {}
        return {
            "schema_version": 2,
            "node_id": entry.id,
            "visited": [entry.id],
            "ended": False,
            "turn": 0,
            "turn_automatic_count": 0,
            "transition_count": 0,
            "transitions": [],
            "waiting_reason": "awaiting_caller",
            "limit_reached": "",
        }
    entry = _legacy_entry_node(workflow)
    if entry is None:
        return {}
    node_id = str(entry["id"])
    return {"node_id": node_id, "visited": [node_id], "ended": False}


def _prepare_turn_v2(
    workflow: AgentWorkflow, state: dict[str, Any], user_text: str
) -> WorkflowTurn:
    node_models = [
        WorkflowNodeModel.model_validate(node)
        for node in workflow.nodes
        if node.get("id")
    ]
    nodes = {node.id: node for node in node_models}
    if not nodes:
        return WorkflowTurn(guidance="", state=dict(state or {}), terminal=False)

    edges = [WorkflowEdgeModel.model_validate(edge) for edge in workflow.edges]
    state = dict(state or {})
    state["schema_version"] = 2
    state["turn"] = int(state.get("turn") or 0) + 1
    state["turn_automatic_count"] = 0
    state["limit_reached"] = ""
    state["limit_detail"] = ""
    turn = int(state["turn"])

    entry = _entry_node(node_models)
    node = nodes.get(str(state.get("node_id") or "")) or entry
    if node is None:
        return WorkflowTurn(guidance="", state=state, terminal=False)
    state["node_id"] = node.id

    _auto_resolve(nodes, edges, state, user_text=user_text, tool_events=[], turn=turn)
    if state.get("limit_reached"):
        node = nodes.get(str(state.get("node_id") or "")) or node
        state["active_node_id"] = node.id
        return WorkflowTurn(
            guidance=_node_instruction(node),
            state=state,
            terminal=False,
        )
    node = nodes.get(str(state.get("node_id") or "")) or node
    guidance = _node_instruction(node)

    if node.kind == "end":
        state["ended"] = True
        state["waiting_reason"] = ""
    elif node.kind == "tool":
        state["waiting_reason"] = "awaiting_tool"
    else:
        state["waiting_reason"] = "awaiting_caller"
    state["active_node_id"] = node.id
    resolve_closing_after_tools = _transition_depends_on_tools(node, nodes, edges)
    if node.kind in {"agent", "transfer"} and not resolve_closing_after_tools:
        closing = workflow_closing_guidance(workflow, state, user_text, [])
        if closing:
            guidance = f"{guidance}\n{closing}".strip()
    return WorkflowTurn(
        guidance=guidance,
        state=state,
        terminal=bool(state.get("ended")),
        resolve_closing_after_tools=resolve_closing_after_tools,
    )


def _advance_state_v2(
    workflow: AgentWorkflow,
    state: dict[str, Any],
    user_text: str,
    *,
    tool_events: list[Any] | None = None,
    blocked: bool = False,
) -> dict[str, Any]:
    node_models = [
        WorkflowNodeModel.model_validate(node)
        for node in workflow.nodes
        if node.get("id")
    ]
    nodes = {node.id: node for node in node_models}
    edges = [WorkflowEdgeModel.model_validate(edge) for edge in workflow.edges]
    state = dict(state or {})
    state["schema_version"] = 2
    if not nodes:
        return state

    turn = int(state.get("turn") or 1)
    node = nodes.get(str(state.get("node_id") or ""))
    if node is None:
        return state
    if state.get("limit_reached"):
        return state
    if blocked:
        state["waiting_reason"] = "blocked"
        state["last_waiting"] = {
            "node_id": node.id,
            "reason": "blocked",
            "turn": turn,
        }
        return state
    if node.kind == "end":
        state["ended"] = True
        return state

    tool_events = tool_events or []
    completion = _node_completion(node) or _default_completion(node)
    tool_name = _config_text(node, "tool", "name")
    if node.kind == "tool" and isinstance(completion, AlwaysCondition):
        completion = ToolResultCondition(type="tool_result", tool=tool_name)
    evaluation = evaluate_condition(completion, user_text=user_text, tool_events=tool_events)
    if not evaluation.passed:
        # A failed tool step may take an explicitly configured error branch.
        # An unconditional fallback is not an error branch and must not advance.
        if node.kind == "tool":
            error_edges = [
                edge for _, edge in _outgoing(edges, node.id)
                if isinstance(edge.condition, ToolResultCondition)
                and edge.condition.tool == tool_name
                and edge.condition.status == "error"
            ]
            edge, branch = _choose_edge(
                error_edges, node.id, user_text=user_text, tool_events=tool_events
            )
            if edge is not None and branch is not None:
                if _append_transition(
                    state,
                    source=node.id,
                    target=edge.to,
                    reason="condition",
                    turn=turn,
                    tool_call_id=branch.tool_call_id,
                    condition=branch.matched,
                    automatic=False,
                    edge=edge,
                ):
                    _auto_resolve(
                        nodes,
                        edges,
                        state,
                        user_text=user_text,
                        tool_events=tool_events,
                        turn=turn,
                    )
                    state["ended"] = (
                        nodes.get(str(state.get("node_id") or "")) is not None
                        and nodes[str(state["node_id"])].kind == "end"
                    )
                    state.pop("active_node_id", None)
                    return state
        state["waiting_reason"] = "completion_not_satisfied"
        state["last_waiting"] = {
            "node_id": node.id,
            "reason": "completion_not_satisfied",
            "detail": evaluation.reason,
            "tool_call_id": evaluation.tool_call_id,
            "turn": turn,
        }
        state.pop("active_node_id", None)
        return state

    edge, branch = _choose_edge(
        edges, node.id, user_text=user_text, tool_events=tool_events
    )
    if edge is None:
        state["waiting_reason"] = "no_matching_branch"
        state["last_waiting"] = {
            "node_id": node.id,
            "reason": "no_matching_branch",
            "turn": turn,
        }
        state.pop("active_node_id", None)
        return state

    if not _append_transition(
        state,
        source=node.id,
        target=edge.to,
        reason="condition" if branch and branch.matched else "fallback",
        turn=turn,
        tool_call_id=(branch.tool_call_id if branch else None)
        or (evaluation.tool_call_id if evaluation else None),
        condition=branch.matched if branch else None,
        automatic=False,
        edge=edge,
    ):
        state.pop("active_node_id", None)
        return state

    _auto_resolve(nodes, edges, state, user_text=user_text, tool_events=tool_events, turn=turn)
    if nodes.get(str(state.get("node_id") or "")) is not None:
        state["ended"] = nodes[str(state["node_id"])].kind == "end"
    state.pop("active_node_id", None)
    return state


def workflow_closing_guidance(
    workflow: AgentWorkflow,
    state: dict[str, Any],
    user_text: str,
    tool_events: list[Any],
) -> str:
    # Closing guidance projects a possible path on a copy, not an observed transition.
    observer_token = _edge_observer.set(None) if _edge_observer.get() is not None else None
    try:
        resolved = _advance_state_v2(workflow, state, user_text, tool_events=tool_events)
    finally:
        if observer_token is not None:
            _edge_observer.reset(observer_token)
    if not resolved.get("ended") or resolved.get("limit_reached"):
        return ""
    return next(
        (
            _node_instruction(WorkflowNodeModel.model_validate(node))
            for node in workflow.nodes
            if node.get("id") == resolved.get("node_id") and node.get("kind") == "end"
        ),
        "",
    )


# --- Legacy version 1 behaviour -------------------------------------------------


def _legacy_nodes(workflow: AgentWorkflow) -> list[dict[str, Any]]:
    return [node for node in workflow.nodes if isinstance(node, dict) and node.get("id")]


def _legacy_node_index(workflow: AgentWorkflow) -> dict[str, dict[str, Any]]:
    return {str(node["id"]): node for node in _legacy_nodes(workflow)}


def _legacy_edges(workflow: AgentWorkflow) -> list[dict[str, Any]]:
    return [edge for edge in workflow.edges if isinstance(edge, dict)]


def _legacy_outgoing(workflow: AgentWorkflow, node_id: str) -> list[dict[str, Any]]:
    return [
        edge
        for edge in _legacy_edges(workflow)
        if str(edge.get("from", "")) == node_id and edge.get("to")
    ]


def _legacy_entry_node(workflow: AgentWorkflow) -> dict[str, Any] | None:
    nodes = _legacy_nodes(workflow)
    for node in nodes:
        if node.get("kind") == "trigger":
            return node
    return nodes[0] if nodes else None


def _legacy_next_node_id(
    workflow: AgentWorkflow, node: dict[str, Any], user_text: str
) -> str | None:
    node_id = str(node.get("id", ""))
    outgoing = _legacy_outgoing(workflow, node_id)
    if not outgoing:
        return None

    if node.get("kind") == "logic":
        lowered = user_text.lower()
        for edge in outgoing:
            label = _text(edge.get("label")).lower()
            if label and label not in _DEFAULT_LABELS and label in lowered:
                return str(edge["to"])
        for edge in outgoing:
            if _text(edge.get("label")).lower() in _DEFAULT_LABELS:
                return str(edge["to"])
    return str(outgoing[0]["to"])


def _prepare_turn_legacy(
    workflow: AgentWorkflow, state: dict[str, Any], user_text: str
) -> WorkflowTurn:
    nodes = _legacy_node_index(workflow)
    if not nodes:
        return WorkflowTurn(guidance="", state=dict(state or {}), terminal=False)

    entry = _legacy_entry_node(workflow)
    state = dict(state or {})
    node_id = str(state.get("node_id") or (entry["id"] if entry else ""))
    node = nodes.get(node_id) or entry
    if node is None:
        return WorkflowTurn(guidance="", state=state, terminal=False)

    if node.get("kind") == "trigger":
        next_id = _legacy_next_node_id(workflow, node, user_text)
        if next_id and next_id in nodes:
            node_id = next_id
            node = nodes[next_id]
            state["node_id"] = node_id
            visited = list(state.get("visited") or [])
            visited.append(node_id)
            state["visited"] = visited[-_MAX_VISITED:]

    guidance = _node_instruction_legacy(node)
    terminal = node.get("kind") == "end"

    next_id = _legacy_next_node_id(workflow, node, user_text)
    next_node = nodes.get(next_id) if next_id else None
    if next_node is not None and next_node.get("kind") == "end":
        closing = _node_instruction_legacy(next_node)
        if closing:
            guidance = f"{guidance}\n{closing}".strip()
        terminal = True

    state["active_node_id"] = str(node.get("id", node_id))
    state["node_id"] = str(node.get("id", node_id))
    return WorkflowTurn(guidance=guidance, state=state, terminal=terminal)


def _advance_state_legacy(
    workflow: AgentWorkflow, state: dict[str, Any], user_text: str
) -> dict[str, Any]:
    nodes = _legacy_node_index(workflow)
    state = dict(state or {})
    node_id = str(state.get("active_node_id") or state.get("node_id") or "")
    node = nodes.get(node_id)
    if node is None:
        return state

    next_id = _legacy_next_node_id(workflow, node, user_text)
    if next_id and next_id in nodes:
        state["node_id"] = next_id
        visited = list(state.get("visited") or [])
        visited.append(next_id)
        state["visited"] = visited[-_MAX_VISITED:]
        state["ended"] = nodes[next_id].get("kind") == "end"
    elif node.get("kind") == "end":
        state["ended"] = True

    state.pop("active_node_id", None)
    return state


def _node_instruction_legacy(node: dict[str, Any]) -> str:
    kind = str(node.get("kind", ""))
    title = _text(node.get("title"))
    subtitle = _text(node.get("subtitle"))
    parts: list[str] = []
    if title:
        parts.append(title)
    if subtitle:
        parts.append(subtitle)

    if kind == "agent":
        instruction = _config_text(node, "instructions", "prompt", "message", "description")
        if instruction:
            parts.append(instruction)
    elif kind == "tool":
        tool_name = _config_text(node, "tool", "name") or title
        required = _config_text(node, "required")
        parts.append(f"Use the {tool_name} tool when it is needed for this step.")
        if required:
            parts.append(f"Required: {required}.")
    elif kind == "logic":
        condition = _config_text(node, "condition", "intents", "required")
        parts.append("Decision point. Follow the branch that matches the caller's intent.")
        if condition:
            parts.append(f"Branch on: {condition}.")
    elif kind == "transfer":
        department = _config_text(node, "department", "target", "number")
        if department:
            parts.append(f"Transfer the caller to {department}.")
        else:
            parts.append("Transfer the caller to a human teammate.")
    elif kind == "end":
        message = _config_text(node, "message", "instructions", "prompt")
        if message:
            parts.append(message)
        parts.append("Close the conversation politely after this reply.")
    elif kind == "trigger":
        message = _config_text(node, "message", "instructions", "prompt")
        if message:
            parts.append(message)
    return " ".join(parts).strip()


def prepare_turn(workflow: AgentWorkflow, state: dict[str, Any], user_text: str) -> WorkflowTurn:
    if workflow_version(workflow) >= 2:
        return _prepare_turn_v2(workflow, state, user_text)
    return _prepare_turn_legacy(workflow, state, user_text)


def advance_state(
    workflow: AgentWorkflow,
    state: dict[str, Any],
    user_text: str,
    *,
    tool_events: list[Any] | None = None,
    blocked: bool = False,
) -> dict[str, Any]:
    if workflow_version(workflow) >= 2:
        return _advance_state_v2(
            workflow, state, user_text, tool_events=tool_events, blocked=blocked
        )
    return _advance_state_legacy(workflow, state, user_text)


def workflow_prompt(turn: WorkflowTurn) -> str:
    if not turn.guidance:
        return ""
    return (
        "Active workflow step. Keep the conversation aligned with it, but do "
        "not mention workflow mechanics or internal step names to the caller.\n"
        f"{turn.guidance}"
    )


# --- Validation -----------------------------------------------------------------


def _issue(
    severity: Literal["error", "warning"],
    code: str,
    message: str,
    *,
    node_id: str | None = None,
    edge_id: str | None = None,
) -> WorkflowValidationIssue:
    return WorkflowValidationIssue(
        severity=severity,
        code=code,
        message=message,
        node_id=node_id,
        edge_id=edge_id,
    )


def validate_workflow_graph(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    schema_version: int = 2,
    available_tools: set[str] | None = None,
) -> list[WorkflowValidationIssue]:
    """Return typed contract and executable-graph issues.

    Contract errors raise ``WorkflowContractError``. Graph issues are returned so
    drafts can be saved and surfaced in the editor; publication and session
    admission reject any ``error`` issue.
    """

    if schema_version < 2:
        return [
            _issue(
                "warning",
                "legacy_workflow",
                "Legacy workflow uses turn-by-turn semantics. Save it in the editor "
                "to adopt validated conditions and explicit completion.",
            )
        ]

    parsed_nodes, parsed_edges = parse_workflow_payload(nodes, edges)
    issues: list[WorkflowValidationIssue] = []
    if not parsed_nodes:
        if parsed_edges:
            issues.append(
                _issue(
                    "error",
                    "edges_without_nodes",
                    "A workflow with no nodes cannot have edges.",
                )
            )
        return issues

    node_by_id: dict[str, WorkflowNodeModel] = {}
    edge_ids: set[str] = set()
    for node in parsed_nodes:
        if not node.id or not re.match(_ID_PATTERN, node.id):
            issues.append(
                _issue(
                    "error",
                    "invalid_node_id",
                    f"Node id '{node.id}' must start with a letter or digit and contain "
                    "only letters, digits, underscores or hyphens.",
                    node_id=node.id,
                )
            )
        if node.id in node_by_id:
            issues.append(
                _issue(
                    "error",
                    "duplicate_node_id",
                    f"Node id '{node.id}' is used more than once.",
                    node_id=node.id,
                )
            )
        node_by_id[node.id] = node

    for edge in parsed_edges:
        if not edge.id or not re.match(_ID_PATTERN, edge.id):
            issues.append(
                _issue(
                    "error",
                    "invalid_edge_id",
                    f"Edge id '{edge.id}' must start with a letter or digit and contain "
                    "only letters, digits, underscores or hyphens.",
                    edge_id=edge.id,
                )
            )
        if edge.id in edge_ids:
            issues.append(
                _issue(
                    "error",
                    "duplicate_edge_id",
                    f"Edge id '{edge.id}' is used more than once.",
                    edge_id=edge.id,
                )
            )
        edge_ids.add(edge.id)
        if edge.from_ not in node_by_id:
            issues.append(
                _issue(
                    "error",
                    "dangling_edge_source",
                    f"Edge '{edge.id}' starts at missing node '{edge.from_}'.",
                    edge_id=edge.id,
                )
            )
        if edge.to not in node_by_id:
            issues.append(
                _issue(
                    "error",
                    "dangling_edge_target",
                    f"Edge '{edge.id}' ends at missing node '{edge.to}'.",
                    edge_id=edge.id,
                )
            )

    triggers = [node for node in parsed_nodes if node.kind == "trigger"]
    if len(triggers) > 1:
        issues.append(
            _issue(
                "error",
                "multiple_triggers",
                "A workflow may have at most one trigger node.",
            )
        )
    if not triggers:
        issues.append(
            _issue(
                "warning",
                "no_trigger",
                "No trigger node is configured; the first node is used as the entry point.",
            )
        )

    outgoing: dict[str, list[WorkflowEdgeModel]] = {node.id: [] for node in parsed_nodes}
    incoming: dict[str, list[WorkflowEdgeModel]] = {node.id: [] for node in parsed_nodes}
    for edge in parsed_edges:
        if edge.from_ in outgoing:
            outgoing[edge.from_].append(edge)
        if edge.to in incoming:
            incoming[edge.to].append(edge)

    if triggers:
        for edge in incoming.get(triggers[0].id, []):
            issues.append(
                _issue(
                    "warning",
                    "trigger_incoming",
                    "The trigger node has an incoming edge; it remains the entry point.",
                    node_id=triggers[0].id,
                    edge_id=edge.id,
                )
            )

    for node in parsed_nodes:
        node_out = outgoing[node.id]
        if node.kind == "end" and node_out:
            issues.append(
                _issue(
                    "error",
                    "end_has_outgoing",
                    f"End node '{node.id}' cannot have outgoing edges.",
                    node_id=node.id,
                )
            )
        if node.kind == "trigger" and not node_out and len(parsed_nodes) > 1:
            issues.append(
                _issue(
                    "error",
                    "trigger_without_outgoing",
                    f"Trigger node '{node.id}' needs an outgoing edge.",
                    node_id=node.id,
                )
            )
        if node.kind == "logic" and not node_out:
            issues.append(
                _issue(
                    "error",
                    "logic_without_outgoing",
                    f"Logic node '{node.id}' needs at least one branch.",
                    node_id=node.id,
                )
            )
        if node.kind == "logic" and node_out:
            fallbacks = [
                edge
                for edge in node_out
                if edge.condition is None or isinstance(edge.condition, AlwaysCondition)
            ]
            if not fallbacks:
                issues.append(
                    _issue(
                        "warning",
                        "logic_without_fallback",
                        f"Logic node '{node.id}' has no fallback edge; an unmatched "
                        "caller turn leaves the step waiting.",
                        node_id=node.id,
                    )
                )
            elif len(fallbacks) > 1:
                issues.append(
                    _issue(
                        "warning",
                        "multiple_fallbacks",
                        f"Logic node '{node.id}' has multiple fallback edges; the first "
                        "declared fallback wins.",
                        node_id=node.id,
                    )
                )

        completion = _node_completion(node)
        if node.kind in {"agent", "transfer"} and completion is not None:
            if isinstance(completion, ToolResultCondition):
                issues.append(
                    _issue(
                        "error",
                        "invalid_completion",
                        f"Node '{node.id}' completion must use caller_text or always, "
                        "not tool_result.",
                        node_id=node.id,
                    )
                )
        if node.kind == "tool":
            tool_name = _config_text(node, "tool", "name")
            if not tool_name:
                issues.append(
                    _issue(
                        "error",
                        "tool_not_selected",
                        f"Tool node '{node.id}' must select a tool.",
                        node_id=node.id,
                    )
                )
            elif available_tools is not None and tool_name not in available_tools:
                issues.append(
                    _issue(
                        "error",
                        "tool_unavailable",
                        f"Tool node '{node.id}' references unavailable tool '{tool_name}'.",
                        node_id=node.id,
                    )
                )
            if completion is not None and not isinstance(
                completion, (ToolResultCondition, AlwaysCondition)
            ):
                issues.append(
                    _issue(
                        "error",
                        "invalid_completion",
                        f"Tool node '{node.id}' completion must use tool_result or always.",
                        node_id=node.id,
                    )
                )
            if (
                isinstance(completion, ToolResultCondition)
                and tool_name
                and completion.tool != tool_name
            ):
                issues.append(
                    _issue(
                        "error",
                        "completion_tool_mismatch",
                        f"Tool node '{node.id}' completion references '{completion.tool}' "
                        f"but the step uses '{tool_name}'.",
                        node_id=node.id,
                    )
                )

        for edge in node_out:
            condition = edge.condition
            if isinstance(condition, ToolResultCondition):
                if available_tools is not None and condition.tool not in available_tools:
                    issues.append(
                        _issue(
                            "error",
                            "condition_tool_unavailable",
                            f"Edge '{edge.id}' references unavailable tool '{condition.tool}'.",
                            edge_id=edge.id,
                        )
                    )
                if node.kind == "tool":
                    tool_name = _config_text(node, "tool", "name")
                    if tool_name and condition.tool != tool_name:
                        issues.append(
                            _issue(
                                "error",
                                "condition_tool_mismatch",
                                f"Edge '{edge.id}' checks tool '{condition.tool}' but the "
                                f"source step uses '{tool_name}'.",
                                edge_id=edge.id,
                            )
                        )

    return issues


def assert_workflow_executable(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    *,
    schema_version: int,
    available_tools: set[str] | None = None,
) -> None:
    issues = validate_workflow_graph(
        nodes,
        edges,
        schema_version=schema_version,
        available_tools=available_tools,
    )
    errors = [issue for issue in issues if issue.severity == "error"]
    if errors:
        raise WorkflowValidationError(errors)
