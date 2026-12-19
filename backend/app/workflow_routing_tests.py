"""Saved assertions over structural, deterministic routing traces."""

from datetime import datetime
from itertools import zip_longest
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.workflow_simulation import MAX_TURNS, SimulationResult, SimulationSource, SimulationTurn

MAX_SAVED_TESTS = 50
# Simulator identifiers are safe raw strings or their opaque digests. The
# simulator's transition limit is lower than this request bound.
TraceID = Annotated[str, Field(pattern=r"^([A-Za-z][A-Za-z0-9_-]{0,63}|opaque:[0-9a-f]{24})$")]


def _validate_storage_strings(value: Any) -> None:
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("NUL is not allowed in saved routing tests")
        value.encode("utf-8")
    elif isinstance(value, dict):
        for key, item in value.items():
            _validate_storage_strings(key)
            _validate_storage_strings(item)
    elif isinstance(value, list):
        for item in value:
            _validate_storage_strings(item)


class ExpectedTransition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    turn: int = Field(ge=1, le=MAX_TURNS)
    edge_id: TraceID
    from_node_id: TraceID
    to_node_id: TraceID


ExpectedTerminalStatus = Literal["end_reached", "input_exhausted"]


class RoutingExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_transitions: list[ExpectedTransition] = Field(max_length=256)
    expected_terminal_status: ExpectedTerminalStatus | None = None

    def to_storage(self) -> list[dict[str, Any]] | dict[str, Any]:
        # Keep the original array for cases that do not check the outcome.
        data = self.model_dump(
            mode="json", include={"expected_transitions", "expected_terminal_status"}
        )
        return data if self.expected_terminal_status is not None else data["expected_transitions"]


def stored_expectation(value: list[dict[str, Any]] | dict[str, Any]) -> RoutingExpectation:
    return RoutingExpectation.model_validate(
        {"expected_transitions": value} if isinstance(value, list) else value
    )


class RoutingTestCreate(RoutingExpectation):
    name: Annotated[str, Field(min_length=1, max_length=80)]
    turns: list[SimulationTurn] = Field(min_length=1, max_length=MAX_TURNS)
    expected_end_node_id: TraceID | None

    @model_validator(mode="after")
    def validate_storage(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("A name is required")
        _validate_storage_strings(self.model_dump(mode="python"))
        return self


class RoutingTestRead(BaseModel):
    id: str
    name: str
    created_at: datetime
    expected_terminal_status: ExpectedTerminalStatus | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class RoutingTestRun(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: SimulationSource


class RoutingDivergence(BaseModel):
    # Zero-based edge index; null means all edges matched but the final node differed.
    edge_index: int | None
    expected_edge_id: str | None
    actual_edge_id: str | None
    expected_end_node_id: str | None
    actual_end_node_id: str | None
    expected_transition: ExpectedTransition | None = None
    actual_transition: ExpectedTransition | None = None


class TerminalMismatch(BaseModel):
    expected: ExpectedTerminalStatus
    actual: ExpectedTerminalStatus


class RoutingTestResult(BaseModel):
    passed: bool
    simulation: SimulationResult
    first_divergence: RoutingDivergence | None
    terminal_mismatch: TerminalMismatch | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


def check_assertion(
    expected_transitions: list[ExpectedTransition],
    expected_end_node_id: str | None,
    result: SimulationResult,
    *,
    expected_terminal_status: ExpectedTerminalStatus | None = None,
) -> RoutingTestResult:
    expected_final = expected_end_node_id
    actual_final = result.final_node_id
    actual_transitions = (
        ExpectedTransition(
            turn=transition.turn,
            edge_id=transition.edge_id,
            from_node_id=transition.from_node_id,
            to_node_id=transition.to_node_id,
        )
        for transition in result.transitions
    )
    divergence = None
    for index, (expected, actual) in enumerate(
        zip_longest(expected_transitions, actual_transitions)
    ):
        if expected != actual:
            divergence = RoutingDivergence(
                edge_index=index,
                expected_edge_id=expected.edge_id if expected is not None else None,
                actual_edge_id=actual.edge_id if actual is not None else None,
                expected_transition=expected,
                actual_transition=actual,
                expected_end_node_id=expected_final,
                actual_end_node_id=actual_final,
            )
            break
    if divergence is None and expected_final != actual_final:
        divergence = RoutingDivergence(
            edge_index=None,
            expected_edge_id=None,
            actual_edge_id=None,
            expected_end_node_id=expected_final,
            actual_end_node_id=actual_final,
        )
    terminal_mismatch = None
    if (
        divergence is None
        and expected_terminal_status is not None
        and result.status != "transition_limit"
        and result.status != expected_terminal_status
    ):
        terminal_mismatch = TerminalMismatch(
            expected=expected_terminal_status, actual=result.status
        )
    return RoutingTestResult(
        passed=(
            divergence is None and terminal_mismatch is None and result.status != "transition_limit"
        ),
        simulation=result,
        first_divergence=divergence,
        terminal_mismatch=terminal_mismatch,
    )
