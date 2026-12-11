"""Gateway relay between the browser audio socket and a private voice worker."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import ExitStack
from typing import Any

from fastapi import WebSocket
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from app import voice_metrics
from app.core.config import get_settings
from app.telemetry import inject_trace_headers, log_event, session_ref, span
from app.voice_auth import VoiceAuthError, sign_assignment
from app.voice_ownership import bind_assignment, finish_assignment, generation_floor
from app.voice_protocol import (
    VOICE_PROTOCOL,
    End,
    Interrupt,
    Ping,
    PlaybackAck,
    SessionAccepted,
    SessionStart,
    UserMessage,
    VoiceMessage,
    VoiceProtocolError,
    decode_audio,
    encode_audio,
    message_to_event,
    parse_message,
    playback_progress_from_command,
    playback_summary_from_command,
)
from app.voice_registry import (
    VoiceAdmissionError,
    VoiceRegistryUnavailable,
    admit_voice_session,
    list_workers,
    release_voice_session,
    verify_voice_session,
)

_ADMISSION_MESSAGES = {
    "already_owned": "This voice session is already connected",
    "workspace_capacity": "Voice capacity reached for this workspace",
    "installation_capacity": "Voice capacity reached for this installation",
    "worker_capacity": "No voice worker capacity is available",
    "no_workers": "No voice worker capacity is available",
    "registry_unavailable": "Voice capacity service is unavailable",
}

#: How long a completed reply id stays in the gateway's summary id window so a
#: genuinely late drain still attaches to the reply that produced it.
PLAYBACK_SUMMARY_GRACE_SECONDS = 5.0


class VoiceBackpressure(RuntimeError):
    pass


class _WorkerHandshakeRejected(RuntimeError):
    """The worker closed or refused before accepting the assignment."""


def _admission_message(reason: str) -> str:
    return _ADMISSION_MESSAGES.get(reason, "Voice capacity is unavailable")


_OWNERSHIP_PROBE_SECONDS = 1.0

#: Spec channel enum; bounded so a misconfigured caller cannot add labels.
_CHANNELS = frozenset({"browser", "worker_preview", "carrier"})


def _bounded_channel(value: str | None) -> str:
    return value if value in _CHANNELS else "worker_preview"


def _relay_channel(voice_io: Any) -> str:
    """Carrier media sockets are distinct from a relayed browser preview."""
    if getattr(voice_io, "expects_playback_ack", False) and getattr(
        voice_io, "stream_sid", None
    ):
        return "carrier"
    return "worker_preview"


def _reconnect_outcome(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, (VoiceProtocolError, _WorkerHandshakeRejected)):
        return "handshake_rejected"
    return "connect_failed"


def _still_owner(session_id: str, worker_id: str, generation: int) -> bool:
    try:
        return verify_voice_session(session_id, worker_id, generation)
    except VoiceRegistryUnavailable:
        # A registry blip must not tear down an otherwise healthy call. Stale
        # commits remain fenced by the database lease/generation at commit time.
        return True


def _handshake_headers(
    settings: Any,
    *,
    proof: str,
    output_rate: int,
    context: Any = None,
    channel: str = "worker_preview",
) -> dict[str, str]:
    """Build the private worker handshake headers and inject trace context.

    ``context`` defaults to the current context, so a caller that builds the
    headers while the gateway admission span is active propagates that span to
    the worker. The browser boundary never contributes a context.
    """
    headers = {
        "Authorization": f"Bearer {settings.voice_worker_secret}",
        "X-OneOne-Voice-Proof": proof,
        "X-OneOne-Output-Rate": str(output_rate),
        "X-OneOne-Playback-Feedback": "1",
        "X-OneOne-Channel": _bounded_channel(channel),
    }
    return inject_trace_headers(headers, context=context)


async def relay_voice_session(
    websocket: WebSocket,
    engine,
    session_id: str,
    workspace_id: str,
    *,
    output_rate: int = 16000,
) -> None:
    """Admit, connect and relay one browser audio session.

    The caller has already authenticated the browser and accepted the socket.
    Once a worker has accepted the assignment this function never retries a
    turn or replays tool effects.
    """
    settings = get_settings()
    if not settings.voice_worker_secret:
        await _browser_error(websocket, "Voice workers are not configured", code=1011)
        return
    exclude: set[str] = set()
    channel = _relay_channel(websocket)
    admission_counted = False
    last_error = "Voice worker is unavailable"
    # The browser boundary is untrusted: a browser-supplied ``traceparent`` is
    # never extracted, so the admission span always starts a fresh trace.
    with ExitStack() as admission_scope:
        admission_span = admission_scope.enter_context(
            span("voice.gateway.admission", session_ref=session_ref(session_id))
        )
        for attempt in range(settings.voice_worker_retries + 1):
            try:
                workers = await asyncio.to_thread(
                    list_workers,
                    stale_after_seconds=max(5, settings.voice_worker_heartbeat_seconds * 3),
                )
                candidates = [
                    worker.worker_id
                    for worker in workers
                    if not worker.draining
                    and worker.active < worker.capacity
                    and worker.worker_id not in exclude
                ]
                # The registry rejects an empty candidate pool before consulting
                # the generation floor, so skip the ownership lookup then.
                floor = (
                    await asyncio.to_thread(generation_floor, engine, session_id, workspace_id)
                    if candidates
                    else 0
                )
                admission = await asyncio.to_thread(
                    admit_voice_session,
                    session_id,
                    workspace_id,
                    workspace_limit=settings.voice_workspace_max_sessions,
                    installation_limit=settings.voice_installation_max_sessions,
                    lease_seconds=settings.voice_ownership_lease_seconds,
                    stale_after_seconds=max(5, settings.voice_worker_heartbeat_seconds * 3),
                    candidate_ids=candidates,
                    generation_floor=floor,
                )
            except VoiceAdmissionError as exc:
                admission_span.set_attribute("outcome", exc.reason)
                voice_metrics.increment("voice.worker.admissions", outcome=exc.reason)
                log_event(
                    "voice.gateway.admission.failed",
                    severity="WARNING",
                    reason=exc.reason,
                    session_ref=session_ref(session_id),
                )
                await _browser_error(
                    websocket,
                    _admission_message(exc.reason),
                    code=(
                        4429
                        if exc.reason.endswith("capacity") or exc.reason == "already_owned"
                        else 1013
                    ),
                )
                return
            except VoiceRegistryUnavailable:
                admission_span.set_attribute("outcome", "registry_unavailable")
                voice_metrics.increment(
                    "voice.worker.admissions", outcome="registry_unavailable"
                )
                log_event(
                    "voice.gateway.admission.failed",
                    severity="WARNING",
                    reason="registry_unavailable",
                    session_ref=session_ref(session_id),
                )
                await _browser_error(websocket, "Voice capacity service is unavailable", code=1013)
                return
            except Exception:  # noqa: BLE001 - never leak raw failure text to the browser
                # An unexpected failure escaping admission (for example a
                # RuntimeError) must not tear the socket down without a bounded
                # response: emit a redacted event and send the bounded error.
                admission_span.set_attribute("outcome", "error")
                voice_metrics.increment("voice.worker.admissions", outcome="error")
                log_event(
                    "voice.gateway.admission.failed",
                    severity="WARNING",
                    reason="unexpected",
                    session_ref=session_ref(session_id),
                )
                await _browser_error(websocket, _admission_message("unexpected"), code=1011)
                return

            if not admission_counted:
                # Admission itself succeeded; a later connect failure is a
                # reconnect, not a second admission.
                voice_metrics.increment("voice.worker.admissions", outcome="admitted")
                admission_counted = True

            try:
                proof = sign_assignment(
                    settings.voice_worker_secret,
                    worker_id=admission.worker_id,
                    session_id=session_id,
                    workspace_id=workspace_id,
                    generation=admission.generation,
                    ttl_seconds=30,
                )
            except VoiceAuthError:
                await asyncio.to_thread(
                    release_voice_session,
                    session_id,
                    admission.worker_id,
                    admission.generation,
                )
                admission_span.set_attribute("outcome", "unavailable")
                await _browser_error(websocket, "Voice assignment is unavailable", code=1011)
                return

            # Built while the admission span is current so the worker session
            # span is its child whichever candidate attempt succeeds.
            headers = _handshake_headers(
                settings,
                proof=proof,
                output_rate=output_rate,
                context=None,
                channel=channel,
            )
            handshake_done = False
            with ExitStack() as attempt_scope:
                attempt_span = attempt_scope.enter_context(
                    span(
                        "voice.gateway.admission.attempt",
                        attempt=attempt,
                        worker_id=admission.worker_id,
                    )
                )
                try:
                    await asyncio.to_thread(
                        bind_assignment, engine, session_id, workspace_id, admission
                    )
                    assignment_callback = getattr(websocket, "voice_assignment_started", None)
                    if assignment_callback is not None:
                        assignment_callback(admission.generation)
                    async with connect(
                        admission.url,
                        additional_headers=headers,
                        subprotocols=[VOICE_PROTOCOL],
                        open_timeout=settings.voice_worker_connect_timeout_seconds,
                        close_timeout=5,
                        max_size=128_000,
                        max_queue=settings.voice_worker_queue_size,
                        ping_interval=10,
                        ping_timeout=20,
                        proxy=None,
                    ) as worker:
                        await asyncio.wait_for(
                            worker.send(
                                SessionStart(
                                    generation=admission.generation,
                                    session_id=session_id,
                                    workspace_id=workspace_id,
                                ).model_dump_json()
                            ),
                            timeout=5,
                        )
                        # The worker only owns the session after it accepts.
                        # Reading the acceptance here keeps a pre-accept
                        # rejection (capacity or configuration) retryable
                        # against another worker.
                        try:
                            raw = await asyncio.wait_for(
                                worker.recv(),
                                timeout=settings.voice_worker_connect_timeout_seconds,
                            )
                        except (TimeoutError, ConnectionClosed, WebSocketException) as exc:
                            raise _WorkerHandshakeRejected("Voice worker did not accept") from exc
                        if isinstance(raw, bytes):
                            raise _WorkerHandshakeRejected(
                                "Voice worker sent audio before accepting"
                            )
                        accepted = parse_message(raw)
                        if not isinstance(accepted, SessionAccepted) or (
                            accepted.generation != admission.generation
                        ):
                            raise _WorkerHandshakeRejected(
                                "Voice worker did not accept the assignment"
                            )
                        handshake_done = True
                        # Admission is complete: end both spans before the long
                        # relay so neither measures the terminal session.
                        attempt_span.set_attribute("outcome", "admitted")
                        attempt_scope.close()
                        admission_span.set_attribute("outcome", "admitted")
                        admission_scope.close()
                        await _relay_connected(
                            websocket,
                            worker,
                            engine,
                            session_id,
                            workspace_id,
                            admission.worker_id,
                            admission.generation,
                            settings,
                        )
                        return
                except (
                    OSError,
                    TimeoutError,
                    WebSocketException,
                    ConnectionClosed,
                    VoiceProtocolError,
                    _WorkerHandshakeRejected,
                ) as exc:
                    last_error = "Voice worker is unavailable"
                    log_event(
                        "voice.gateway.connect.failed",
                        severity="WARNING",
                        reason="connect_error",
                        session_ref=session_ref(session_id),
                        worker_id=admission.worker_id,
                    )
                    if handshake_done:
                        await _end_if_owned(
                            engine,
                            session_id,
                            workspace_id,
                            admission.worker_id,
                            admission.generation,
                            "Voice worker disconnected",
                        )
                        await _browser_error(websocket, "Voice worker disconnected", code=1013)
                        return
                    voice_metrics.increment(
                        "voice.relay.reconnects", outcome=_reconnect_outcome(exc)
                    )
                    attempt_span.set_attribute("outcome", "unavailable")
                    await asyncio.to_thread(
                        release_voice_session,
                        session_id,
                        admission.worker_id,
                        admission.generation,
                    )
                    exclude.add(admission.worker_id)
                except Exception:  # noqa: BLE001 - no replay after a started session
                    last_error = "Voice worker is unavailable"
                    log_event(
                        "voice.gateway.relay.failed",
                        severity="ERROR",
                        reason="unexpected",
                        session_ref=session_ref(session_id),
                        worker_id=admission.worker_id,
                    )
                    if handshake_done:
                        await _end_if_owned(
                            engine,
                            session_id,
                            workspace_id,
                            admission.worker_id,
                            admission.generation,
                            "Voice gateway failed",
                        )
                        await _browser_error(websocket, "Voice gateway failed", code=1013)
                        return
                    voice_metrics.increment(
                        "voice.relay.reconnects", outcome="connect_failed"
                    )
                    attempt_span.set_attribute("outcome", "error")
                    await asyncio.to_thread(
                        release_voice_session,
                        session_id,
                        admission.worker_id,
                        admission.generation,
                    )
                    exclude.add(admission.worker_id)
        admission_span.set_attribute("outcome", "unavailable")
    await _browser_error(websocket, last_error, code=1013)


async def _end_if_owned(
    engine,
    session_id: str,
    workspace_id: str,
    worker_id: str,
    generation: int,
    outcome: str,
) -> dict | None:
    try:
        return await asyncio.to_thread(
            finish_assignment, engine, session_id, workspace_id, worker_id, generation, outcome
        )
    except Exception:  # noqa: BLE001 - cleanup is best effort
        log_event(
            "voice.gateway.finalization.failed",
            severity="ERROR",
            reason="unexpected",
            session_ref=session_ref(session_id),
            worker_id=worker_id,
        )
    finally:
        try:
            await asyncio.to_thread(release_voice_session, session_id, worker_id, generation)
        except VoiceRegistryUnavailable:
            pass


async def _browser_error(websocket: WebSocket, detail: str, *, code: int) -> None:
    try:
        await asyncio.wait_for(websocket.send_json({"type": "error", "detail": detail}), timeout=5)
    except Exception:  # noqa: BLE001 - the browser may already be gone
        pass
    try:
        await websocket.close(code=code)
    except Exception:  # noqa: BLE001 - the browser may already be gone
        pass


async def _queue_json(queue: asyncio.Queue, event: dict) -> None:
    try:
        queue.put_nowait(("json", event))
    except asyncio.QueueFull as exc:
        raise VoiceBackpressure("Browser event queue is full") from exc


async def _relay_connected(
    websocket: WebSocket,
    worker,
    engine,
    session_id: str,
    workspace_id: str,
    worker_id: str,
    generation: int,
    settings,
) -> None:
    queue_size = settings.voice_worker_queue_size
    to_worker: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
    to_browser: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
    ended = asyncio.Event()
    ended_payload: dict[str, Any] | None = None
    ended_sent = False
    browser_outcome: str | None = None
    # Browser playback feedback is relayed only after the worker advertises the
    # capability in ``audio.ready`` and only for the reply the worker is still
    # producing. Older workers never see the new control message.
    feedback_enabled = False
    known_playback_ids: dict[str, None] = {}
    feedback_forwarded = 0
    feedback_rejected = 0
    # Playback summaries are a second, independently gated capability. The known
    # id window is widened to 3 (the 2 current ids plus one grace entry) and
    # evicted by age so a genuinely late drain is not lost, but an id is never
    # reassigned to a later reply.
    summary_enabled = False
    known_summary_ids: dict[str, float] = {}
    summary_accepted: dict[str, None] = {}
    summary_last_at = 0.0
    summary_forwarded = 0
    summary_rejected = 0

    def _prune_summary_window(now: float) -> None:
        for stale in [
            key
            for key, seen_at in known_summary_ids.items()
            if now - seen_at > PLAYBACK_SUMMARY_GRACE_SECONDS
        ]:
            del known_summary_ids[stale]
        while len(known_summary_ids) > 3:
            del known_summary_ids[next(iter(known_summary_ids))]

    def _remember_summary_id(playback_id: str, now: float) -> None:
        # Refresh recency so the newest reply is retained last.
        known_summary_ids.pop(playback_id, None)
        known_summary_ids[playback_id] = now
        _prune_summary_window(now)

    def _remember_accepted_summary(playback_id: str) -> None:
        summary_accepted[playback_id] = None
        while len(summary_accepted) > 3:
            del summary_accepted[next(iter(summary_accepted))]

    async def browser_reader() -> str:
        nonlocal browser_outcome, feedback_enabled, feedback_forwarded, feedback_rejected
        nonlocal summary_enabled, summary_last_at, summary_forwarded, summary_rejected
        try:
            while True:
                try:
                    message = await asyncio.wait_for(
                        websocket.receive(),
                        timeout=settings.voice_worker_idle_timeout_seconds,
                    )
                except TimeoutError:
                    return "timeout"
                except Exception:  # noqa: BLE001 - socket may close mid-read
                    return "disconnect"
                if message["type"] == "websocket.disconnect":
                    return "disconnect"
                if ended.is_set():
                    # The carrier adapter still consumes playback marks inside receive().
                    # Incoming PCM and commands no longer have a worker to receive them.
                    continue
                if message.get("bytes") is not None:
                    audio = message["bytes"]
                    if (
                        not audio
                        or len(audio) % 2
                        or len(audio) > settings.voice_worker_frame_bytes
                    ):
                        await _queue_json(
                            to_browser,
                            {"type": "error", "detail": "Invalid PCM frame"},
                        )
                        continue
                    try:
                        to_worker.put_nowait(("bytes", encode_audio(generation, audio)))
                    except asyncio.QueueFull as exc:
                        raise VoiceBackpressure("Voice input queue is full") from exc
                    continue
                raw = message.get("text") or ""
                if len(raw) > 16_000:
                    await _queue_json(
                        to_browser,
                        {"type": "error", "detail": "Control frame too large"},
                    )
                    continue
                try:
                    command = json.loads(raw)
                except json.JSONDecodeError:
                    await _queue_json(
                        to_browser,
                        {"type": "error", "detail": "Audio control messages must be JSON"},
                    )
                    continue
                if not isinstance(command, dict):
                    await _queue_json(
                        to_browser,
                        {"type": "error", "detail": "Audio control messages must be objects"},
                    )
                    continue
                kind = command.get("type")
                try:
                    if kind == "user_message":
                        text = command.get("text")
                        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
                            raise VoiceProtocolError("Invalid caller text")
                        message_model: VoiceMessage = UserMessage(
                            generation=generation, text=text.strip()
                        )
                    elif kind == "interrupt":
                        message_model = Interrupt(
                            generation=generation, request_id=command.get("request_id")
                        )
                    elif kind == "playback":
                        message_model = PlaybackAck(
                            generation=generation,
                            playback_id=command.get("playback_id"),
                            status=command.get("status"),
                            played_ms=int(command.get("played_ms") or 0),
                            position_ms=command.get("position_ms"),
                        )
                    elif kind == "end":
                        outcome = command.get("outcome")
                        browser_outcome = str(outcome)[:200] if outcome else None
                        message_model = End(generation=generation, outcome=browser_outcome)
                    elif kind == "ping":
                        message_model = Ping(generation=generation)
                    elif kind == "playback.progress":
                        # Browser playback feedback is advisory. When the worker
                        # has not advertised support (older worker) or the id is
                        # not the reply currently being produced, drop it here so
                        # a strict parser never sees the new control message.
                        if not feedback_enabled:
                            feedback_rejected += 1
                            continue
                        try:
                            progress = playback_progress_from_command(
                                command, generation=generation
                            )
                        except VoiceProtocolError:
                            feedback_rejected += 1
                            continue
                        if progress.playback_id not in known_playback_ids:
                            feedback_rejected += 1
                            continue
                        try:
                            to_worker.put_nowait(("json", progress.model_dump_json()))
                        except asyncio.QueueFull:
                            # Never let advisory feedback push the call into
                            # backpressure or delay a following interrupt/end.
                            feedback_rejected += 1
                            continue
                        feedback_forwarded += 1
                        continue
                    elif kind == "playback.summary":
                        # A bounded, advisory terminal summary. Dropped (and
                        # counted) for older workers, unknown/stale/duplicate
                        # ids, a rate-limit hit, a malformed frame or a full
                        # queue. It must never displace control or audio.
                        if not summary_enabled:
                            summary_rejected += 1
                            continue
                        try:
                            summary = playback_summary_from_command(
                                command, generation=generation
                            )
                        except VoiceProtocolError:
                            summary_rejected += 1
                            continue
                        now = time.monotonic()
                        _prune_summary_window(now)
                        if summary.playback_id not in known_summary_ids:
                            summary_rejected += 1
                            continue
                        if now - summary_last_at < 1.0:
                            summary_rejected += 1
                            continue
                        if summary.playback_id in summary_accepted:
                            summary_rejected += 1
                            continue
                        try:
                            to_worker.put_nowait(("json", summary.model_dump_json()))
                        except asyncio.QueueFull:
                            summary_rejected += 1
                            continue
                        # The gateway only relays. The worker owns recording the
                        # summary (and the missing case) so one observation is
                        # counted exactly once across both hops. Mark the id
                        # accepted only after the enqueue succeeded so a full
                        # queue does not consume the accept-once token.
                        _remember_accepted_summary(summary.playback_id)
                        summary_last_at = now
                        summary_forwarded += 1
                        continue
                    else:
                        await _queue_json(
                            to_browser,
                            {
                                "type": "error",
                                "detail": (
                                    "Unknown audio message type. Send PCM16 bytes, "
                                    "'user_message', 'interrupt', 'playback', "
                                    "'playback.progress', 'playback.summary', 'end', "
                                    "or 'ping'."
                                ),
                            },
                        )
                        continue
                except (VoiceProtocolError, ValueError):
                    await _queue_json(
                        to_browser,
                        {"type": "error", "detail": "Invalid audio control message"},
                    )
                    continue
                try:
                    to_worker.put_nowait(("json", message_model.model_dump_json()))
                except asyncio.QueueFull as exc:
                    raise VoiceBackpressure("Voice input queue is full") from exc
                if kind == "end":
                    return "end"
        except VoiceBackpressure:
            return "backpressure"
        except Exception:  # noqa: BLE001 - report a bounded failure to the supervisor
            return "error"

    async def worker_sender() -> str:
        try:
            while True:
                _kind, payload = await to_worker.get()
                async with asyncio.timeout(5):
                    await worker.send(payload)
        except (TimeoutError, ConnectionClosed, WebSocketException):
            return "send_error"
        except Exception:  # noqa: BLE001 - transport failure
            return "send_error"

    async def browser_sender() -> str:
        nonlocal ended_sent
        last_probe = 0.0
        owner = True
        try:
            while True:
                kind, payload = await to_browser.get()
                terminal_event = kind == "json" and payload.get("type") == "session.ended"
                now = time.monotonic()
                if not terminal_event and now - last_probe >= _OWNERSHIP_PROBE_SECONDS:
                    last_probe = now
                    owner = await asyncio.to_thread(
                        _still_owner, session_id, worker_id, generation
                    )
                if not terminal_event and not owner:
                    return "ownership_lost"
                # Carrier adapters block the terminal event until the final
                # playback mark is echoed. Give that drain its full budget.
                send_timeout = (
                    float(getattr(websocket, "playback_drain_timeout_seconds", 5.0)) + 5.0
                    if terminal_event
                    else 5.0
                )
                async with asyncio.timeout(send_timeout):
                    if kind == "bytes":
                        await websocket.send_bytes(payload)
                    else:
                        await websocket.send_json(payload)
                        if payload.get("type") == "session.ended":
                            ended_sent = True
                            return "ended"
        except Exception:  # noqa: BLE001 - slow or closed browser
            return "send_error"

    async def worker_reader() -> str:
        nonlocal ended_payload, feedback_enabled, summary_enabled
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(
                        worker.recv(),
                        timeout=settings.voice_worker_idle_timeout_seconds,
                    )
                except TimeoutError:
                    return "timeout"
                except (ConnectionClosed, WebSocketException):
                    return "closed"
                except Exception:  # noqa: BLE001 - worker transport failure
                    return "error"
                if isinstance(raw, bytes):
                    try:
                        frame_generation, pcm = decode_audio(raw)
                    except VoiceProtocolError:
                        return "protocol_error"
                    if frame_generation != generation:
                        continue
                    try:
                        to_browser.put_nowait(("bytes", pcm))
                    except asyncio.QueueFull as exc:
                        raise VoiceBackpressure("Browser audio queue is full") from exc
                    continue
                try:
                    message = parse_message(raw)
                except VoiceProtocolError:
                    return "protocol_error"
                if message.generation != generation:
                    continue
                event = message_to_event(message)
                if event is None:
                    continue
                if event["type"] == "audio.ready":
                    if getattr(message, "playback_feedback", False):
                        feedback_enabled = True
                    if getattr(message, "playback_summary", False):
                        summary_enabled = True
                elif event["type"] == "audio.started" and event.get("playback_id"):
                    response_id = event["playback_id"]
                    # The browser can drain the previous reply after receiving
                    # the next start event. The worker also validates ownership.
                    known_playback_ids[response_id] = None
                    if len(known_playback_ids) > 2:
                        del known_playback_ids[next(iter(known_playback_ids))]
                    # Widen the summary window by one grace entry (3 total),
                    # evicted by age in the reader.
                    _remember_summary_id(response_id, time.monotonic())
                try:
                    to_browser.put_nowait(("json", event))
                except asyncio.QueueFull as exc:
                    raise VoiceBackpressure("Browser event queue is full") from exc
                if event["type"] == "session.ended":
                    ended_payload = event
                    ended.set()
                    return "ended"
        except VoiceBackpressure:
            return "backpressure"
        except Exception:  # noqa: BLE001 - report a bounded failure to the supervisor
            return "error"

    browser_reader_task = asyncio.create_task(browser_reader(), name="browser_reader")
    worker_reader_task = asyncio.create_task(worker_reader(), name="worker_reader")
    browser_sender_task = asyncio.create_task(browser_sender(), name="browser_sender")
    worker_sender_task = asyncio.create_task(worker_sender(), name="worker_sender")
    all_tasks = {
        browser_reader_task,
        worker_reader_task,
        browser_sender_task,
        worker_sender_task,
    }
    reason = "closed"
    try:
        while True:
            done, _pending = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)
            if worker_reader_task in done:
                reason = worker_reader_task.result()
                break
            if browser_reader_task in done:
                reason = browser_reader_task.result()
                if reason == "end":
                    try:
                        await asyncio.wait_for(ended.wait(), timeout=5)
                    except TimeoutError:
                        pass
                elif reason == "disconnect":
                    try:
                        to_worker.put_nowait(("json", End(generation=generation).model_dump_json()))
                    except asyncio.QueueFull:
                        pass
                    try:
                        await asyncio.wait_for(ended.wait(), timeout=2)
                    except TimeoutError:
                        pass
                break
            if browser_sender_task in done:
                reason = "browser_send_error"
                break
            if worker_sender_task in done:
                reason = "worker_send_error"
                break
        # The worker can finish while its final PCM and completion events are
        # still queued. Let the ordered sender reach the terminal event first,
        # including a carrier's playback-mark drain before it closes.
        if ended.is_set() and not browser_sender_task.done():
            drain_timeout = (
                float(getattr(websocket, "playback_drain_timeout_seconds", 5.0)) + 5.0
            )
            try:
                await asyncio.wait_for(browser_sender_task, timeout=drain_timeout)
            except TimeoutError:
                pass
    finally:
        for task in all_tasks:
            task.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)

    if ended_payload is not None and not ended_sent:
        try:
            await asyncio.wait_for(
                websocket.send_json(ended_payload),
                timeout=float(getattr(websocket, "playback_drain_timeout_seconds", 5.0)) + 5.0,
            )
        except Exception:  # noqa: BLE001 - browser may be gone
            pass
        ended_sent = True

    if not ended.is_set():
        outcome = {
            "end": browser_outcome or "Voice preview ended",
            "disconnect": "Voice preview disconnected",
            "timeout": "Voice session timed out",
            "worker_closed": "Voice worker disconnected",
            "closed": "Voice worker disconnected",
            "worker_send_error": "Voice worker disconnected",
            "browser_send_error": "Voice browser disconnected",
            "backpressure": "Voice stream backpressure",
            "protocol_error": "Voice protocol error",
            "error": "Voice gateway failed",
        }.get(reason, "Voice gateway failed")
        payload = await _end_if_owned(
            engine,
            session_id,
            workspace_id,
            worker_id,
            generation,
            outcome,
        )
        if payload is not None:
            try:
                await asyncio.wait_for(
                    websocket.send_json({"type": "session.ended", "session": payload}),
                    timeout=float(getattr(websocket, "playback_drain_timeout_seconds", 5.0))
                    + 5.0,
                )
            except Exception:
                pass  # A disconnected or slow browser cannot delay capacity release.
    try:
        await asyncio.to_thread(release_voice_session, session_id, worker_id, generation)
    except VoiceRegistryUnavailable:
        pass
    log_event(
        "voice.session.closed",
        session_ref=session_ref(session_id),
        worker_id=worker_id,
        outcome=reason,
    )
