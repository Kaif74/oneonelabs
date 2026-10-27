"""Local audio transport helpers.

The heavy audio path is intentionally dependency-light: ffmpeg provides both
Whisper transcription and Flite synthesis, so the prototype does not need GPU
wheels or cloud keys. Pipecat orchestration lives in ``app.audio_pipeline`` and
is imported lazily so the default API install stays small.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

from app.core.config import Settings, get_settings

BACKEND_DIR = Path(__file__).resolve().parent.parent
_PCM_SAMPLE_WIDTH = 2
_PCM_CHANNELS = 1


class AudioUnavailableError(RuntimeError):
    """The local audio stack is not installed or configured."""


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def resolve_model_path(settings: Settings) -> Path:
    path = Path(settings.stt_model_path).expanduser()
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return path


def audio_available(settings: Settings | None = None) -> bool:
    settings = settings or get_settings()
    if not settings.audio_enabled:
        return False
    if importlib.util.find_spec("pipecat") is None:
        return False
    if ffmpeg_path() is None:
        return False
    return resolve_model_path(settings).is_file()


def audio_status(settings: Settings | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    available = audio_available(settings)
    return {
        "audio_available": available,
        "audio_transport": "pipecat-websocket" if available else None,
        "stt_provider": "ffmpeg-whisper" if available else "unavailable",
        "tts_provider": "ffmpeg-flite" if available else "unavailable",
    }


def _no_window() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _filter_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _run(command: list[str], *, cwd: str, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        timeout=timeout,
        check=False,
        creationflags=_no_window(),
    )


def write_wav(path: Path, audio: bytes, sample_rate: int) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(_PCM_CHANNELS)
        handle.setsampwidth(_PCM_SAMPLE_WIDTH)
        handle.setframerate(sample_rate)
        handle.writeframes(audio)


def transcribe_pcm(audio: bytes, sample_rate: int = 16000) -> str:
    """Transcribe mono PCM16 audio with ffmpeg's whisper filter."""
    if len(audio) < sample_rate // 10 * _PCM_SAMPLE_WIDTH:
        return ""
    settings = get_settings()
    binary = ffmpeg_path()
    model = resolve_model_path(settings)
    if binary is None:
        raise AudioUnavailableError("ffmpeg is not installed")
    if not model.is_file():
        raise AudioUnavailableError(f"Whisper model not found at {model}")

    with tempfile.TemporaryDirectory(prefix="oneone-stt-") as tmp:
        tmp_path = Path(tmp)
        write_wav(tmp_path / "input.wav", audio, sample_rate)
        relative_model = _filter_path(os.path.relpath(model, tmp_path))
        destination = "transcript.txt"
        filter_graph = (
            f"whisper=model={relative_model}:language={settings.stt_language}"
            f":format=text:destination={destination}:use_gpu=false:queue=1000"
        )
        result = _run(
            [
                binary,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "input.wav",
                "-af",
                filter_graph,
                "-f",
                "null",
                "-",
            ],
            cwd=tmp,
            timeout=90,
        )
        transcript_path = tmp_path / destination
        if not transcript_path.is_file():
            if result.returncode != 0:
                detail = result.stderr.decode("utf-8", "replace").strip()
                raise AudioUnavailableError(f"Whisper failed: {detail[-400:]}")
            return ""
        return transcript_path.read_text(encoding="utf-8", errors="replace").strip()


def synthesize_pcm(text: str, voice: str = "slt", sample_rate: int = 16000) -> bytes:
    """Synthesize a spoken reply with ffmpeg's Flite filter as mono PCM16."""
    cleaned = " ".join(text.split()).strip()
    if not cleaned:
        return b""
    cleaned = cleaned[:1200]
    binary = ffmpeg_path()
    if binary is None:
        raise AudioUnavailableError("ffmpeg is not installed")

    with tempfile.TemporaryDirectory(prefix="oneone-tts-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "speech.txt").write_text(cleaned, encoding="utf-8")
        filter_graph = f"flite=textfile=speech.txt:voice={voice}"
        result = _run(
            [
                binary,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                filter_graph,
                "-ar",
                str(sample_rate),
                "-ac",
                str(_PCM_CHANNELS),
                "-f",
                "s16le",
                "-",
            ],
            cwd=tmp,
            timeout=60,
        )
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", "replace").strip()
            raise AudioUnavailableError(f"Flite failed: {detail[-400:]}")
        audio = result.stdout
        return audio[: len(audio) - (len(audio) % 2)]
