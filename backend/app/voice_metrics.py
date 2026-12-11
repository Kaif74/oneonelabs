"""Thin instrument registry for the voice stage instrumentation (PR 2).

``voice_metrics`` owns three contracts on top of PR 1's
:func:`app.telemetry.get_meter`:

1. **Seconds only.** Every duration histogram declares ``unit="s"`` and the
   fixed :data:`SECONDS_BUCKETS`, so no milliseconds enter a metric instrument.
2. **Low-cardinality labels only.** :func:`labels` keeps just
   :data:`METRIC_LABELS`; ``session_ref``/``turn_id``/``playback_id`` are never
   metric labels.
3. **Never raise into the audio path.** Instrument creation and recording are
   guarded: an unexpected SDK error degrades to a no-op, and a name outside the
   frozen sets is dropped rather than raising.
"""

from __future__ import annotations

from app import telemetry

#: Explicit histogram buckets in **seconds**. The 1.2 s bucket is the release
#: gate reference and must be present in every duration histogram.
SECONDS_BUCKETS: tuple[float, ...] = (0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.2, 1.5, 2.0, 3.0, 5.0)

#: The only histogram names this module will record; anything else is dropped.
HISTOGRAM_NAMES: frozenset[str] = frozenset(
    {
        "voice.stt.connect.duration",
        "voice.stt.endpoint.duration",
        "voice.stt.utterance_end.delay",
        "voice.turn.queue_wait.duration",
        "voice.llm.first_delta.duration",
        "voice.llm.complete.duration",
        "voice.tts.first_pcm.duration",
        "voice.media.first_send.duration",
        "voice.turn.provider_eos_to_first_audio.duration",
        "voice.turn.start_to_first_audio",
        "voice.pipecat.bridge.duration",
        "voice.carrier.mark.duration",
    }
)

#: The only counter names this module will increment; anything else is dropped.
COUNTER_NAMES: frozenset[str] = frozenset(
    {
        "voice.turn.attempts",
        "voice.turn.completions",
        "voice.turn.cancellations",
        "voice.turn.timeouts",
        "voice.turn.failures",
        "voice.worker.admissions",
        "voice.ownership.losses",
        "voice.relay.reconnects",
        "voice.echo.suppressed",
        "voice.interruptions",
        "voice.stale_audio.discarded",
        "voice.carrier.marks",
        "voice.provider.errors",
    }
)

#: The only gauge names this module will set; anything else is dropped.
GAUGE_NAMES: frozenset[str] = frozenset(
    {
        "voice.worker.active",
        "voice.worker.capacity",
        "voice.sessions.active",
    }
)

#: The allowlist of metric label keys. ``status`` and ``decision`` are included
#: because the PR 4 dashboard groups by them.
METRIC_LABELS: frozenset[str] = frozenset(
    {
        "channel",
        "execution_mode",
        "outcome",
        "decision",
        "status",
        "reason",
        "stage",
        "provider",
        "codec",
    }
)

#: Cached instruments keyed by name, invalidated whenever the meter changes.
_meter: object | None = None
_histograms: dict[str, object] = {}
_counters: dict[str, object] = {}
_gauges: dict[str, object] = {}


def reset_voice_metrics_for_tests() -> None:
    """Drop the cached instruments so a new meter (or test) starts clean."""
    global _meter
    _meter = None
    _histograms.clear()
    _counters.clear()
    _gauges.clear()


def _current_meter() -> object:
    """Return the current meter, refreshing the cache when it changes."""
    global _meter
    meter = telemetry.get_meter()
    if meter is not _meter:
        _meter = meter
        _histograms.clear()
        _counters.clear()
        _gauges.clear()
    return meter


def labels(**fields: str) -> dict[str, str]:
    """Keep only allowlisted label keys with string values."""
    return {key: str(value) for key, value in fields.items() if key in METRIC_LABELS}


def _histogram(name: str) -> object | None:
    instrument = _histograms.get(name)
    if instrument is None:
        try:
            instrument = _current_meter().create_histogram(  # type: ignore[attr-defined]
                name,
                unit="s",
                explicit_bucket_boundaries_advisory=SECONDS_BUCKETS,
            )
        except Exception:  # noqa: BLE001 - telemetry must never break audio
            return None
        _histograms[name] = instrument
    return instrument


def _counter(name: str) -> object | None:
    instrument = _counters.get(name)
    if instrument is None:
        try:
            instrument = _current_meter().create_counter(name)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - telemetry must never break audio
            return None
        _counters[name] = instrument
    return instrument


def record_duration(name: str, seconds: float, **label_fields: str) -> None:
    """Record one duration (in seconds) on histogram ``name``.

    A name outside :data:`HISTOGRAM_NAMES` is dropped: calling with an unknown
    name is a programming error, not a runtime failure, so it never raises into
    the audio path.
    """
    if name not in HISTOGRAM_NAMES:
        return
    instrument = _histogram(name)
    if instrument is None:
        return
    try:
        instrument.record(float(seconds), attributes=labels(**label_fields))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - telemetry must never break audio
        return


def _gauge(name: str) -> object | None:
    instrument = _gauges.get(name)
    if instrument is None:
        try:
            instrument = _current_meter().create_gauge(name)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - telemetry must never break audio
            return None
        _gauges[name] = instrument
    return instrument


def set_gauge(name: str, value: float, **label_fields: str) -> None:
    """Set gauge ``name`` to an absolute ``value``; unknown names are dropped.

    Gauges are aggregate state (active workers, capacity), never per-session, so
    a caller can set the current number on every authoritative change instead of
    reading a store at scrape time.
    """
    if name not in GAUGE_NAMES:
        return
    instrument = _gauge(name)
    if instrument is None:
        return
    try:
        instrument.set(float(value), attributes=labels(**label_fields))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - telemetry must never break audio
        return


def increment(name: str, amount: int = 1, **label_fields: str) -> None:
    """Add ``amount`` to counter ``name``; unknown names are dropped."""
    if name not in COUNTER_NAMES:
        return
    instrument = _counter(name)
    if instrument is None:
        return
    try:
        instrument.add(int(amount), attributes=labels(**label_fields))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - telemetry must never break audio
        return


__all__ = [
    "COUNTER_NAMES",
    "GAUGE_NAMES",
    "HISTOGRAM_NAMES",
    "METRIC_LABELS",
    "SECONDS_BUCKETS",
    "increment",
    "labels",
    "record_duration",
    "reset_voice_metrics_for_tests",
    "set_gauge",
]
