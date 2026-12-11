"""Shared playback and carrier instruments, recorded once per observation.

Both the worker path and the local path parse summaries inside
``stream_deepgram`` (via ``InternalVoiceIO`` and ``BrowserVoiceIO``), so that
one function is the single recorder for every accepted or missing summary. The
gateway only relays what the browser sent; recording there too would double
count. Keeping the instruments here (rather than importing playback concerns
into PR 2's stage modules) is what guarantees one definition per observation.

Only enumerated values and bounded ids cross into telemetry: counters and
histograms carry low-cardinality labels (``status``, ``engine``,
``timing_source``, ``outcome``); identifiers live on spans/log records where
the PR 1 allowlist filters them. Durations are recorded in seconds.
"""

from __future__ import annotations

from typing import Any

from app import telemetry
from app.voice_protocol import PlaybackSummary

_METER_NAME = "oneone.voice.playback"


def _new_instruments() -> dict[str, Any]:
    meter = telemetry.get_meter(_METER_NAME)
    return {
        "summaries": meter.create_counter("voice.playback.summaries"),
        "underruns": meter.create_counter("voice.playback.underruns"),
        "overruns": meter.create_counter("voice.playback.overruns"),
        "playback_duration": meter.create_histogram("voice.playback.duration", unit="s"),
        "underrun_duration": meter.create_histogram("voice.playback.underrun.duration", unit="s"),
        "carrier_marks": meter.create_counter("voice.carrier.marks"),
        "carrier_mark_duration": meter.create_histogram("voice.carrier.mark.duration", unit="s"),
    }


# Instruments are bound to a meter, and tests swap the meter provider between
# cases. Cache by meter identity so a reconfigured provider gets fresh
# instruments without recreating them on every call.
_cached_meter: Any = None
_cached: dict[str, Any] | None = None


def _instruments() -> dict[str, Any]:
    global _cached_meter, _cached
    meter = telemetry.get_meter(_METER_NAME)
    if _cached is None or meter is not _cached_meter:
        _cached = _new_instruments()
        _cached_meter = meter
    return _cached


def _reset_for_tests() -> None:
    """Drop cached instruments so a fresh meter provider is picked up."""
    global _cached_meter, _cached
    _cached_meter = None
    _cached = None


def record_playback_summary(
    *, summary: PlaybackSummary, session_ref: str | None = None
) -> None:
    """Record one accepted browser summary (counter, histograms, span, log)."""
    instruments = _instruments()
    instruments["summaries"].add(1, {"status": summary.status})
    if summary.underruns:
        instruments["underruns"].add(
            summary.underruns,
            {"engine": summary.engine, "timing_source": summary.timing_source},
        )
    if summary.dropped_samples:
        instruments["overruns"].add(
            summary.dropped_samples,
            {"engine": summary.engine, "timing_source": summary.timing_source},
        )
    instruments["playback_duration"].record(
        max(0.0, summary.engine_seconds),
        {
            "engine": summary.engine,
            "status": summary.status,
            "timing_source": summary.timing_source,
        },
    )
    if summary.underrun_ms > 0:
        instruments["underrun_duration"].record(
            summary.underrun_ms / 1000.0,
            {"engine": summary.engine, "timing_source": summary.timing_source},
        )
    with telemetry.span(
        "voice.playback",
        session_ref=session_ref,
        playback_id=summary.playback_id,
        turn_id=summary.turn_id,
        outcome=summary.status,
    ):
        pass
    telemetry.log_event(
        "voice.playback.summary",
        session_ref=session_ref,
        playback_id=summary.playback_id,
        turn_id=summary.turn_id,
        outcome=summary.status,
    )


def record_missing_summary(
    *,
    playback_id: str | None,
    turn_id: str | None,
    session_ref: str | None = None,
) -> None:
    """Record exactly one ``status="missing"`` observation for a terminal reply."""
    _instruments()["summaries"].add(1, {"status": "missing"})
    telemetry.log_event(
        "voice.playback.summary",
        session_ref=session_ref,
        playback_id=playback_id,
        turn_id=turn_id,
        outcome="missing",
    )


def record_carrier_mark(
    *,
    outcome: str,
    send_to_mark_ms: float | None,
    playback_id: str | None = None,
    session_ref: str | None = None,
) -> None:
    """Record one carrier mark outcome (counter, optional duration, span).

    ``send_to_mark_ms`` is ``None`` when no mark latency exists (for example a
    drain timeout), in which case the duration histogram is skipped rather than
    recording a misleading zero.
    """
    instruments = _instruments()
    instruments["carrier_marks"].add(1, {"outcome": outcome})
    if send_to_mark_ms is not None:
        instruments["carrier_mark_duration"].record(
            max(0.0, send_to_mark_ms) / 1000.0, {"outcome": outcome}
        )
    with telemetry.span(
        "voice.carrier.playback",
        session_ref=session_ref,
        playback_id=playback_id,
        outcome=outcome,
    ):
        pass


__all__ = [
    "record_carrier_mark",
    "record_missing_summary",
    "record_playback_summary",
]
