"""A cancelled voice turn must not commit or repeat a started tool action.

``turn_events`` cancels the worker thread through its ``cancelled`` flag. This
test drives the real generator with a fake blocking model call that records tool
starts and commits, then closes the generator mid-turn.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from app.runtime_stream import turn_events


def test_cancelled_turn_does_not_commit_or_repeat_a_tool(monkeypatch):
    state = {"tools": 0, "commits": 0}

    class DummySession:
        info: dict = {}

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr("app.runtime_stream.TenantSession", lambda *_a, **_k: DummySession())
    monkeypatch.setattr(
        "app.runtime_stream.resolve_runtime",
        lambda _session, _session_id: SimpleNamespace(agent_id="agent"),
    )
    monkeypatch.setattr(
        "app.runtime_stream.resolve_agent",
        lambda _session, _agent_id: SimpleNamespace(id="agent"),
    )

    def fake_process_message(
        _session, _runtime, _agent, _text, *, on_delta=None, check_cancelled=None
    ):
        # The tool action has already started exactly once.
        state["tools"] += 1
        if on_delta is not None:
            on_delta("partial")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if check_cancelled is not None:
                check_cancelled()
            time.sleep(0.002)
        # Only reached if cancellation was ignored.
        state["commits"] += 1

    monkeypatch.setattr("app.runtime_stream.process_message", fake_process_message)

    async def run():
        events = []
        generator = turn_events(None, "session", "workspace", "hold on")
        try:
            async for event in generator:
                events.append(event)
                break
        finally:
            await generator.aclose()
        return events

    events = asyncio.run(run())

    assert state["tools"] == 1
    assert state["commits"] == 0
    assert [event["type"] for event in events] == ["assistant.delta"]