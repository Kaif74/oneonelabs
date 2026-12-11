"""Bounded async bridge to the shared synchronous execution engine."""

import asyncio
import concurrent.futures
import threading
from collections.abc import AsyncIterator
from contextvars import copy_context

from app import voice_metrics
from app.core.db import TenantSession
from app.runtime import process_message, resolve_agent, resolve_runtime, voice_llm_request
from app.telemetry import log_event, session_ref, span
from app.voice_ownership import VoiceOwnershipLost

_voice_turn_executor = concurrent.futures.ThreadPoolExecutor(thread_name_prefix="voice-turn")


class TurnCancelled(RuntimeError):
    pass


async def turn_events(
    engine,
    session_id: str,
    workspace_id: str,
    text: str,
    *,
    guard=None,
    cancellable_llm: bool = False,
    delivery_note: str | None = None,
    channel: str | None = None,
    execution_mode: str | None = None,
) -> AsyncIterator[dict]:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=32)
    cancelled = threading.Event()

    def check():
        if cancelled.is_set():
            raise TurnCancelled("Turn cancelled")
        if guard is not None:
            guard()

    def put(event):
        check()
        pending = asyncio.run_coroutine_threadsafe(queue.put(event), loop)
        try:
            pending.result(timeout=5)
        except concurrent.futures.TimeoutError as exc:
            pending.cancel()
            raise TurnCancelled("Slow consumer") from exc

    async def put_model_delta(piece):
        if cancelled.is_set():
            raise TurnCancelled("Turn cancelled")
        try:
            async with asyncio.timeout(5):
                await queue.put({"type": "assistant.delta", "text": piece})
        except TimeoutError as exc:
            raise TurnCancelled("Slow consumer") from exc

    def request_completion(request, stream: bool):
        if cancelled.is_set():
            raise TurnCancelled("Turn cancelled")
        pending = asyncio.run_coroutine_threadsafe(
            request(put_model_delta if stream else None), loop
        )
        while True:
            if cancelled.is_set():
                pending.cancel()
                raise TurnCancelled("Turn cancelled")
            try:
                return pending.result(timeout=0.05)
            except concurrent.futures.TimeoutError:
                if pending.done():
                    return pending.result()

    def run():
        token = voice_llm_request.set(request_completion if cancellable_llm else None)
        transport_labels = {
            key: value
            for key, value in {
                "channel": channel,
                "execution_mode": execution_mode,
            }.items()
            if value is not None
        }
        try:
            with TenantSession(engine, workspace_id=workspace_id) as session:
                if cancellable_llm:
                    session.info["voice_output"] = True
                if delivery_note:
                    session.info["voice_delivery_note"] = delivery_note
                if guard is not None:
                    session.info["voice_fence"] = guard
                with span(
                    "voice.llm",
                    session_ref=session_ref(session_id),
                    **transport_labels,
                ):
                    runtime = resolve_runtime(session, session_id)
                    agent = resolve_agent(session, runtime.agent_id)
                    reply = process_message(
                        session,
                        runtime,
                        agent,
                        text,
                        on_delta=lambda piece: put({"type": "assistant.delta", "text": piece}),
                        check_cancelled=check,
                    )
                put({"type": "assistant.completed", **reply.model_dump(mode="json")})
        except (TurnCancelled, VoiceOwnershipLost):
            pass
        except Exception:
            if not cancelled.is_set():
                voice_metrics.increment(
                    "voice.provider.errors",
                    provider="llm",
                    stage="llm",
                    **transport_labels,
                )
                log_event(
                    "voice.turn.failed",
                    severity="ERROR",
                    reason="unexpected",
                    session_ref=session_ref(session_id),
                )
                put({"type": "error", "detail": "Agent turn failed; check provider connections"})
        finally:
            voice_llm_request.reset(token)

    if cancellable_llm:
        # A turn can occupy a thread while it waits on provider I/O. Keep the
        # transport's ownership checks and audio processing on their own pool.
        task = loop.run_in_executor(_voice_turn_executor, copy_context().run, run)
    else:
        task = asyncio.create_task(asyncio.to_thread(run))
    event_task = None
    try:
        async with asyncio.timeout(120):
            while True:
                event_task = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {event_task, task}, return_when=asyncio.FIRST_COMPLETED
                )
                if event_task in done:
                    yield event_task.result()
                else:
                    event_task.cancel()
                    if queue.empty():
                        break
                    continue
                if task.done() and queue.empty():
                    break
    finally:
        cancelled.set()
        if event_task and not event_task.done():
            event_task.cancel()
        # HTTP reads have a bounded timeout; no detached thread may commit a cancelled turn.
        await asyncio.shield(task)
