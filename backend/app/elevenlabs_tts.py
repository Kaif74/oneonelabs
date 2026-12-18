"""Opt-in ElevenLabs PCM synthesis for private Browser Voice Preview.

The shared turn loop sends Speak/Flush/Clear commands. This adapter translates
them to bounded HTTP streams while keeping the existing playback generations.
No provider body, credential, or caller text is included in diagnostics.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable

import httpx
from anyio import CancelScope, move_on_after

from app.provider_network import AsyncPublicProviderTransport
from app.provider_verification import ProviderProbeError, _require_success

ELEVENLABS_ENDPOINT = "https://api.elevenlabs.io"
ELEVENLABS_MODEL = "eleven_flash_v2_5"
ELEVENLABS_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"
ELEVENLABS_VOICE_PATTERN = r"^[A-Za-z0-9]{20}$"
ELEVENLABS_SAMPLE_RATE = 16_000
_MAX_TEXT = 8_000
_TEARDOWN_SECONDS = 2.0
_MAX_AUDIO_BYTES = 32_000 * 60
_PCM_TYPES = {"audio/pcm", "audio/x-pcm", "audio/raw", "application/octet-stream"}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(6.0),
        follow_redirects=False,
        trust_env=False,
        transport=AsyncPublicProviderTransport(),
    )


async def probe_elevenlabs_voice(voice: str, api_key: str) -> None:
    """Check access to the selected voice's metadata, not synthesis permission."""
    if not re.fullmatch(ELEVENLABS_VOICE_PATTERN, voice):
        raise ProviderProbeError(
            422, "provider_voice_unavailable", "Enter a valid ElevenLabs voice ID."
        )
    try:
        async with asyncio.timeout(8), _client() as client:
            async with client.stream(
                "GET", f"{ELEVENLABS_ENDPOINT}/v1/voices/{voice}",
                headers={"xi-api-key": api_key, "accept-encoding": "identity"},
            ) as response:
                if response.status_code == 404:
                    raise ProviderProbeError(
                        422, "provider_voice_unavailable", "The selected voice was not found."
                    )
                _require_success(response)
                body = bytearray()
                async for piece in response.aiter_bytes(chunk_size=4096):
                    body.extend(piece)
                    if len(body) > 256_000:
                        raise ValueError("Voice metadata is too large")
                if not isinstance(data := json.loads(body), dict) or data.get("voice_id") != voice:
                    raise ValueError("Unexpected voice metadata")
    except (TimeoutError, httpx.TimeoutException):
        raise ProviderProbeError(
            504, "provider_timeout", "The provider did not respond in time."
        ) from None
    except (ValueError, RecursionError, httpx.HTTPError):
        raise ProviderProbeError(
            502, "provider_invalid_response", "The provider did not return usable voice metadata."
        ) from None


class ElevenLabsPreviewTTS:
    """One ordered stream at a time; Clear cancels it and drops queued PCM."""

    def __init__(self, *, read_api_key: Callable[[], str], voice: str, model: str):
        self._read_api_key = read_api_key
        self._voice = voice
        self._model = model
        self._generation = 0
        if model != ELEVENLABS_MODEL or not re.fullmatch(ELEVENLABS_VOICE_PATTERN, voice):
            raise ValueError("Unsupported synthesis configuration")
        self._queued_chars = 0
        self._requests: asyncio.Queue[tuple[int, str | None]] = asyncio.Queue(maxsize=8)
        self._frames: asyncio.Queue[tuple[int, bytes | str]] = asyncio.Queue(maxsize=16)
        self._client: httpx.AsyncClient | None = None
        self._worker: asyncio.Task | None = None
        self._request: asyncio.Task | None = None

    async def __aenter__(self) -> ElevenLabsPreviewTTS:
        self._client = _client()
        self._worker = asyncio.create_task(self._run())
        return self

    async def __aexit__(self, *_exc) -> None:
        # The owning socket can use level cancellation. Don't let a cancelled
        # preview skip HTTP transport cleanup, and don't wait indefinitely.
        with CancelScope(shield=True):
            try:
                if self._worker is not None:
                    self._worker.cancel()
                    await asyncio.wait((self._worker,), timeout=_TEARDOWN_SECONDS)
                    if self._worker.done() and not self._worker.cancelled():
                        self._worker.exception()
            finally:
                if self._client is not None:
                    with move_on_after(_TEARDOWN_SECONDS):
                        await self._client.aclose()

    async def send(self, message: str) -> None:
        command = json.loads(message)
        kind = command["type"]
        if kind == "Speak":
            text = command["text"].strip()
            if text:
                self._queued_chars += len(text)
                if self._queued_chars > _MAX_TEXT:
                    raise ValueError("Synthesis text exceeded its limit")
                await self._requests.put((self._generation, text))
        elif kind == "Flush":
            self._queued_chars = 0
            await self._requests.put((self._generation, None))
        elif kind == "Clear":
            self._generation += 1
            self._queued_chars = 0
            for queue in (self._requests, self._frames):
                while not queue.empty():
                    queue.get_nowait()
            if self._request is not None:
                self._request.cancel()
            self._frames.put_nowait((self._generation, '{"type":"Cleared"}'))
        else:
            raise ValueError("Unsupported synthesis command")

    def __aiter__(self) -> ElevenLabsPreviewTTS:
        return self

    async def __anext__(self) -> bytes | str:
        while True:
            generation, frame = await self._frames.get()
            if generation == self._generation:
                return frame

    async def _run(self) -> None:
        failed_generation = None
        while True:
            generation, text = await self._requests.get()
            if generation != self._generation or generation == failed_generation:
                continue
            if text is None:
                await self._frames.put((generation, '{"type":"Flushed"}'))
                continue
            self._request = asyncio.create_task(self._stream(generation, text))
            try:
                if not await self._request:
                    failed_generation = generation
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise
                # Clear cancelled this request, not this worker.
            finally:
                self._request = None

    async def _stream(self, generation: int, text: str) -> bool:
        assert self._client is not None
        try:
            total = 0
            async with asyncio.timeout(30):
                # Queued phrases can outlive a settings change. Check the same
                # credential when dispatching each POST, never when queuing text.
                api_key = await asyncio.to_thread(self._read_api_key)
                if generation != self._generation:
                    return False
                async with self._client.stream(
                    "POST",
                    f"{ELEVENLABS_ENDPOINT}/v1/text-to-speech/{self._voice}/stream",
                    params={"output_format": "pcm_16000"},
                    headers={"xi-api-key": api_key, "accept-encoding": "identity"},
                    json={"text": text, "model_id": self._model},
                ) as response:
                    if response.status_code != 200 or (
                        response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                        not in _PCM_TYPES
                    ):
                        raise ValueError("Synthesis request failed")
                    async for piece in response.aiter_bytes(chunk_size=640):
                        if generation != self._generation:
                            return False
                        total += len(piece)
                        if total > _MAX_AUDIO_BYTES or len(piece) % 2:
                            raise ValueError("Synthesis audio exceeded its limit or was not PCM16")
                        await self._frames.put((generation, piece))
                    if not total:
                        raise ValueError("Synthesis returned no audio")
            return True
        except (TimeoutError, httpx.HTTPError, ValueError):
            if generation == self._generation:
                await self._frames.put((generation, '{"type":"Error"}'))
            return False
