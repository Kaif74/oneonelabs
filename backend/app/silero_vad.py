"""Local Silero VAD for fast end-of-speech detection.

The preview streams PCM16 to Deepgram, which does its own server-side
endpointing. Deepgram's endpointing is intentionally slow-ish (hundreds of ms)
and is the main source of "dead air" after the caller stops speaking. Running
Silero locally lets us detect the end of an utterance sooner and send Deepgram a
``Finalize`` message, which flushes the final transcript immediately. Deepgram's
own endpointing remains configured as a slower fallback.

The ONNX model is bundled under ``app/assets/silero_vad.onnx`` (Silero VAD, MIT)
and runs on CPU through ``onnxruntime``; no torch dependency is required.
"""

from __future__ import annotations

import logging
from pathlib import Path
from threading import Lock

import numpy as np

from app.core.config import get_settings

logger = logging.getLogger("oneone.vad")

WINDOW_SAMPLES = 512  # Silero v5 expects 512 samples at 16 kHz (32 ms)
CONTEXT_SAMPLES = 64  # the wrapper prepends the previous 64 samples (576 total)
BYTES_PER_SAMPLE = 2

_sessions: dict[str, object] = {}
_sessions_lock = Lock()


def _session_for(model_path: Path):
    key = str(model_path.resolve())
    with _sessions_lock:
        session = _sessions.get(key)
        if session is None:
            import onnxruntime as ort

            session = ort.InferenceSession(key, providers=["CPUExecutionProvider"])
            _sessions[key] = session
        return session


class SileroVad:
    """Thin ONNX wrapper; ``probability`` consumes one 512-sample window."""

    def __init__(self, model_path: Path, *, sample_rate: int = 16000) -> None:
        self._session = _session_for(model_path)
        self._sample_rate = np.array(sample_rate, dtype=np.int64)
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)
        self._lock = Lock()

    def reset(self) -> None:
        with self._lock:
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
            self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def probability(self, samples: np.ndarray) -> float:
        window = samples.reshape(1, -1).astype(np.float32)
        with self._lock:
            model_input = np.concatenate([self._context, window], axis=1)
            output, self._state = self._session.run(
                None,
                {
                    "input": model_input,
                    "state": self._state,
                    "sr": self._sample_rate,
                },
            )
            self._context = model_input[:, -CONTEXT_SAMPLES:]
        return float(output[0, 0])


class SileroGate:
    """Hysteresis gate that emits one ``start``/``end`` transition per utterance."""

    def __init__(
        self,
        vad: SileroVad,
        *,
        threshold: float = 0.5,
        min_speech_ms: int = 200,
        min_silence_ms: int = 350,
        window_ms: int = 32,
    ) -> None:
        self._vad = vad
        self._threshold = threshold
        self._min_speech = max(1, round(min_speech_ms / max(1, window_ms)))
        self._min_silence = max(1, round(min_silence_ms / max(1, window_ms)))
        self._buffer = bytearray()
        self._speech = 0
        self._silence = 0
        self._active = False

    def reset(self) -> None:
        self._buffer.clear()
        self._speech = 0
        self._silence = 0
        self._active = False
        self._vad.reset()

    def push(self, pcm16: bytes) -> str | None:
        """Feed PCM16 16 kHz mono; return ``"start"``, ``"end"`` or ``None``."""

        if not pcm16:
            return None
        self._buffer.extend(pcm16)
        window_bytes = WINDOW_SAMPLES * BYTES_PER_SAMPLE
        transition: str | None = None
        while len(self._buffer) >= window_bytes:
            frame = bytes(self._buffer[:window_bytes])
            del self._buffer[:window_bytes]
            samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768.0
            probability = self._vad.probability(samples)
            if probability >= self._threshold:
                self._speech += 1
                self._silence = 0
                if not self._active and self._speech >= self._min_speech:
                    self._active = True
                    transition = transition or "start"
            else:
                self._silence += 1
                self._speech = 0
                if self._active and self._silence >= self._min_silence:
                    self._active = False
                    self._vad.reset()
                    transition = "end"
        return transition


def build_silero_gate() -> SileroGate | None:
    """Build the gate when enabled and the model is present; otherwise ``None``."""

    settings = get_settings()
    if not settings.silero_vad_enabled:
        return None
    configured = settings.silero_vad_model_path.strip()
    model_path = (
        Path(configured).expanduser()
        if configured
        else Path(__file__).with_name("assets") / "silero_vad.onnx"
    )
    if not model_path.is_file():
        logger.info("Silero VAD model not found at %s; using Deepgram endpointing", model_path)
        return None
    try:
        vad = SileroVad(model_path)
    except Exception:  # noqa: BLE001 - optional accelerator, never fatal
        logger.exception("Silero VAD could not be loaded; using Deepgram endpointing")
        return None
    return SileroGate(
        vad,
        threshold=settings.silero_vad_threshold,
        min_speech_ms=settings.silero_vad_min_speech_ms,
        min_silence_ms=settings.silero_vad_min_silence_ms,
    )