"""Pipecat transcription-to-runtime pipeline for BYOK worker turns.

Speech WebSocket adapters supply finalized transcriptions and consume incremental
runtime events for synthesis. Every worker turn traverses the same Pipecat frame
processors and shared application runtime, including cancellation and fencing.
"""

import asyncio
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pipecat.frames.frames import Frame, TranscriptionFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import WorkerRunner
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app import telemetry, voice_metrics
from app.runtime_stream import turn_events


@dataclass
class RuntimeEventFrame(Frame):
    event: dict = field(default_factory=dict)
    delivered: asyncio.Event = field(default_factory=asyncio.Event)


class RuntimeTurnProcessor(FrameProcessor):
    def __init__(
        self,
        engine,
        session_id,
        workspace_id,
        guard,
        on_done,
        delivery_note=None,
        channel=None,
        execution_mode=None,
    ):
        super().__init__()
        self.engine = engine
        self.session_id = session_id
        self.workspace_id = workspace_id
        self.guard = guard
        self.on_done = on_done
        self.delivery_note = delivery_note
        self.channel = channel
        self.execution_mode = execution_mode

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return
        try:
            async with aclosing(
                turn_events(
                    self.engine,
                    self.session_id,
                    self.workspace_id,
                    frame.text,
                    guard=self.guard,
                    cancellable_llm=True,
                    delivery_note=self.delivery_note,
                    channel=self.channel,
                    execution_mode=self.execution_mode,
                )
            ) as events:
                async for event in events:
                    output = RuntimeEventFrame(event=event)
                    await self.push_frame(output, direction)
                    await asyncio.wait_for(output.delivered.wait(), timeout=5)
        finally:
            await self.on_done()


class RuntimeEventSink(FrameProcessor):
    def __init__(self, queue):
        super().__init__()
        self.queue = queue

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, RuntimeEventFrame):
            await asyncio.wait_for(self.queue.put(frame.event), timeout=5)
            frame.delivered.set()
        else:
            await self.push_frame(frame, direction)


async def pipecat_turn_events(
    engine,
    session_id,
    workspace_id,
    text,
    *,
    guard,
    delivery_note=None,
    channel: str | None = None,
    execution_mode: str | None = None,
):
    queue = asyncio.Queue(maxsize=32)
    worker = PipelineWorker(
        Pipeline(
            [
                RuntimeTurnProcessor(
                    engine,
                    session_id,
                    workspace_id,
                    guard,
                    lambda: worker.stop_when_done(),
                    delivery_note=delivery_note,
                    channel=channel,
                    execution_mode=execution_mode,
                ),
                RuntimeEventSink(queue),
            ]
        ),
        params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=16000),
        enable_rtvi=False,
        cancel_on_idle_timeout=False,
        enable_turn_tracking=False,
    )
    runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
    bridge_started = time.monotonic()
    bridge_labels = {
        key: value
        for key, value in {
            "channel": channel,
            "execution_mode": execution_mode,
        }.items()
        if value is not None
    }
    # Manual bridge span only: Pipecat's native tracing is never enabled.
    with telemetry.span("voice.pipecat.bridge", **bridge_labels):
        task = None
        pending = None
        try:
            await runner.add_workers(worker)
            task = asyncio.create_task(runner.run())
            await worker.queue_frame(
                TranscriptionFrame(
                    text=text,
                    user_id="caller",
                    timestamp=datetime.now(UTC).isoformat(),
                    finalized=True,
                )
            )
            async with asyncio.timeout(120):
                while True:
                    pending = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait(
                        {pending, task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if pending in done:
                        yield pending.result()
                    else:
                        pending.cancel()
                        if queue.empty():
                            await task
                            break
                    if task.done() and queue.empty():
                        await task
                        break
        finally:
            if pending and not pending.done():
                pending.cancel()
            if task is not None and not task.done():
                await worker.cancel(reason="Voice turn cancelled")
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
            await runner.cleanup()
            voice_metrics.record_duration(
                "voice.pipecat.bridge.duration",
                time.monotonic() - bridge_started,
                **bridge_labels,
            )
