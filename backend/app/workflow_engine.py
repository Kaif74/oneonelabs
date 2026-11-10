"""Deterministic workflow guidance for the agent runtime.

Workflow nodes are stored as JSON documents from the workflow editor. The
runtime uses them as an explicit conversation plan: each turn is anchored to
one node, the node's instructions are added to the system prompt, and the
state advances along the configured edges.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, select

from app.execution_config import current_config
from app.models import AgentWorkflow

_MAX_VISITED = 100
_DEFAULT_LABELS = {"default", "else", "fallback", "otherwise", "*"}


@dataclass
class WorkflowTurn:
    guidance: str
    state: dict[str, Any]
    terminal: bool


def load_workflow(session: Session, agent_id: str) -> AgentWorkflow | None:
    config = current_config.get()
    if config is not None:
        item = config["workflow"]
        return AgentWorkflow(**item) if item and item["nodes"] else None
    workflow = session.exec(select(AgentWorkflow).where(AgentWorkflow.agent_id == agent_id)).first()
    if workflow is None or not workflow.nodes:
        return None
    return workflow


def _nodes(workflow: AgentWorkflow) -> list[dict[str, Any]]:
    return [node for node in workflow.nodes if isinstance(node, dict) and node.get("id")]


def _node_index(workflow: AgentWorkflow) -> dict[str, dict[str, Any]]:
    return {str(node["id"]): node for node in _nodes(workflow)}


def _edges(workflow: AgentWorkflow) -> list[dict[str, Any]]:
    return [edge for edge in workflow.edges if isinstance(edge, dict)]


def _outgoing(workflow: AgentWorkflow, node_id: str) -> list[dict[str, Any]]:
    return [
        edge for edge in _edges(workflow) if str(edge.get("from", "")) == node_id and edge.get("to")
    ]


def _entry_node(workflow: AgentWorkflow) -> dict[str, Any] | None:
    nodes = _nodes(workflow)
    for node in nodes:
        if node.get("kind") == "trigger":
            return node
    return nodes[0] if nodes else None


def _config(node: dict[str, Any]) -> dict[str, Any]:
    value = node.get("config")
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _config_text(node: dict[str, Any], *keys: str) -> str:
    config = _config(node)
    for key in keys:
        text = _text(config.get(key))
        if text:
            return text
    return ""


def _node_instruction(node: dict[str, Any]) -> str:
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


def _next_node_id(workflow: AgentWorkflow, node: dict[str, Any], user_text: str) -> str | None:
    node_id = str(node.get("id", ""))
    outgoing = _outgoing(workflow, node_id)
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


def initial_state(workflow: AgentWorkflow) -> dict[str, Any]:
    entry = _entry_node(workflow)
    if entry is None:
        return {}
    node_id = str(entry["id"])
    return {"node_id": node_id, "visited": [node_id], "ended": False}


def prepare_turn(workflow: AgentWorkflow, state: dict[str, Any], user_text: str) -> WorkflowTurn:
    nodes = _node_index(workflow)
    if not nodes:
        return WorkflowTurn(guidance="", state=dict(state or {}), terminal=False)

    entry = _entry_node(workflow)
    state = dict(state or {})
    node_id = str(state.get("node_id") or (entry["id"] if entry else ""))
    node = nodes.get(node_id) or entry
    if node is None:
        return WorkflowTurn(guidance="", state=state, terminal=False)

    # A trigger node only marks the entry point; start with the first real step.
    if node.get("kind") == "trigger":
        next_id = _next_node_id(workflow, node, user_text)
        if next_id and next_id in nodes:
            node_id = next_id
            node = nodes[next_id]
            state["node_id"] = node_id
            visited = list(state.get("visited") or [])
            visited.append(node_id)
            state["visited"] = visited[-_MAX_VISITED:]

    guidance = _node_instruction(node)
    terminal = node.get("kind") == "end"

    # If this step leads straight into an end node, include the closing line in
    # the same reply and finish the session afterwards.
    next_id = _next_node_id(workflow, node, user_text)
    next_node = nodes.get(next_id) if next_id else None
    if next_node is not None and next_node.get("kind") == "end":
        closing = _node_instruction(next_node)
        if closing:
            guidance = f"{guidance}\n{closing}".strip()
        terminal = True

    state["active_node_id"] = str(node.get("id", node_id))
    state["node_id"] = str(node.get("id", node_id))
    return WorkflowTurn(guidance=guidance, state=state, terminal=terminal)


def advance_state(workflow: AgentWorkflow, state: dict[str, Any], user_text: str) -> dict[str, Any]:
    nodes = _node_index(workflow)
    state = dict(state or {})
    node_id = str(state.get("active_node_id") or state.get("node_id") or "")
    node = nodes.get(node_id)
    if node is None:
        return state

    next_id = _next_node_id(workflow, node, user_text)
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


def workflow_prompt(turn: WorkflowTurn) -> str:
    if not turn.guidance:
        return ""
    return (
        "Active workflow step. Keep the conversation aligned with it, but do "
        "not mention workflow mechanics or internal step names to the caller.\n"
        f"{turn.guidance}"
    )
