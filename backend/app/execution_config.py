"""Immutable execution data shared by the runtime's adapters through a scoped context."""

from contextlib import contextmanager
from contextvars import ContextVar

current_config: ContextVar[dict | None] = ContextVar("execution_config", default=None)


@contextmanager
def execution_config(snapshot):
    token = current_config.set(snapshot)
    try:
        yield
    finally:
        current_config.reset(token)
