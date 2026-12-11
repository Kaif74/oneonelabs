"""A cancelled voice turn must not commit or repeat a started tool action.

``turn_events`` cancels the worker thread through its ``cancelled`` flag. This
test drives the real generator with a fake blocking model call that records tool
starts and commits, then closes the generator mid-turn.
"""

from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import httpx

from app import runtime
from app.runtime_stream import turn_events
from app.telemetry import session_ref


def test_turn_failure_logs_structured_event_without_provider_exception_details(monkeypatch, caplog):
    logger = logging.getLogger("oneone.telemetry")
    # Application logging setup can replace the root handlers during the suite.
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    monkeypatch.setattr(logger, "propagate", False)
    caplog.set_level(logging.ERROR, logger=logger.name)
    monkeypatch.setattr("app.runtime_stream.TenantSession", lambda *_, **_kwargs: nullcontext())
    monkeypatch.setattr(
        "app.runtime_stream.resolve_runtime", lambda *_: SimpleNamespace(agent_id="agent")
    )
    monkeypatch.setattr("app.runtime_stream.resolve_agent", lambda *_: object())

    def fail(*_args, **_kwargs):
        cause = ValueError("synthetic-sensitive-cause")
        raise httpx.LocalProtocolError("synthetic-sensitive-header") from cause

    monkeypatch.setattr("app.runtime_stream.process_message", fail)

    async def run():
        return [event async for event in turn_events(None, "session", "workspace", "hello")]

    assert asyncio.run(run()) == [
        {"type": "error", "detail": "Agent turn failed; check provider connections"}
    ]
    [record] = [record for record in caplog.records if record.name == logger.name]
    assert record.getMessage() == "voice.turn.failed"
    assert record.telemetry == {"reason": "unexpected", "session_ref": session_ref("session")}
    assert record.exc_info is None
    assert "synthetic-sensitive" not in caplog.text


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


def test_model_deltas_flow_when_all_voice_turn_threads_are_busy(monkeypatch):
    opened = []
    settings = SimpleNamespace(
        allow_installation_llm=True,
        llm_api_key="",
        llm_base_url="https://example.com",
        llm_timeout_seconds=2,
    )

    class Session:
        def __init__(self):
            self.info = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    def process(session, *_args, on_delta, check_cancelled):
        assert session.info["voice_output"] is True
        runtime._post_completion({}, settings, on_delta)
        return SimpleNamespace(model_dump=lambda **_: {})

    async def run():
        all_opened = asyncio.Event()

        async def provider(request):
            opened.append(request)
            if len(opened) == 2:
                all_opened.set()
            await all_opened.wait()
            return httpx.Response(
                200, text='data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
            )

        monkeypatch.setattr(
            "app.runtime._voice_http_client",
            lambda _: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
        )

        async def consume(session_id):
            return [
                event
                async for event in turn_events(
                    None, session_id, "workspace", "hello", cancellable_llm=True
                )
            ]

        async with asyncio.timeout(2):
            return await asyncio.gather(consume("a"), consume("b"))

    monkeypatch.setattr("app.runtime_stream.TenantSession", lambda *_a, **_k: Session())
    monkeypatch.setattr(
        "app.runtime_stream.resolve_runtime", lambda *_: SimpleNamespace(agent_id="agent")
    )
    monkeypatch.setattr("app.runtime_stream.resolve_agent", lambda *_: object())
    monkeypatch.setattr("app.runtime_stream.process_message", process)
    with ThreadPoolExecutor(max_workers=2) as executor:
        monkeypatch.setattr("app.runtime_stream._voice_turn_executor", executor)
        assert (
            asyncio.run(run())
            == [[{"type": "assistant.delta", "text": "hi"}, {"type": "assistant.completed"}]] * 2
        )
