"""Request-scoped evaluation adapters. Never inherited by unrelated live sessions."""

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EvaluationPolicy:
    fixtures: dict[str, Any]
    deadline: float | None = None


evaluation_policy: ContextVar[EvaluationPolicy | None] = ContextVar(
    "evaluation_policy", default=None
)
