"""Bounded, ordered admission of caller turns for one voice session.

Provider finals and typed messages arrive on independent tasks, so the queue is
the single place that decides ordering and de-duplication. Admission never
blocks and never grows without bound: when the single-slot queue behind the
running turn is full, the newest caller speech is merged into the queued turn so
nothing the caller said is lost.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass

from app import voice_metrics

QUEUED = "queued"
MERGED = "merged"
DUPLICATE = "duplicate"
EMPTY = "empty"
DROPPED = "dropped"


@dataclass(frozen=True, slots=True)
class VoiceTurn:
    """Caller input and its timing, bound for the lifetime of this turn."""

    text: str
    admitted_at: float
    provider_eos_at: float | None = None


class VoiceTurnQueue:
    """Ordered turn queue with de-duplication and lossless overflow merging."""

    def __init__(
        self,
        *,
        maxsize: int = 2,
        dedupe_seconds: float = 1.5,
        max_chars: int = 4000,
    ) -> None:
        self._maxsize = max(1, maxsize)
        self._dedupe_seconds = max(0.0, dedupe_seconds)
        self._max_chars = max(1, max_chars)
        self._turns: deque[VoiceTurn] = deque()
        self._last: tuple[str, float] | None = None
        self._ready = asyncio.Event()
        self.last_wait_seconds = 0.0

    def __len__(self) -> int:
        return len(self._turns)

    @property
    def ready(self) -> bool:
        return bool(self._turns)

    def is_duplicate(
        self, text: str, *, new_utterance: bool = False, now: float | None = None
    ) -> bool:
        """Check for a provider replay without changing the queue."""
        if new_utterance:
            return False
        cleaned = " ".join(text.split())
        current = time.monotonic() if now is None else now
        return any(queued.text == cleaned for queued in self._turns) or (
            self._last is not None
            and self._last[0] == cleaned
            and current - self._last[1] <= self._dedupe_seconds
        )

    def admit(
        self,
        text: str,
        *,
        new_utterance: bool = False,
        now: float | None = None,
        provider_eos_at: float | None = None,
    ) -> str:
        """Queue a caller turn, de-duplicate a provider repeat, or merge.

        Returns one of ``queued``, ``merged``, ``duplicate``, ``empty`` or
        ``dropped``. ``merged`` keeps the caller's words when the queue is full;
        ``dropped`` replaces a stale queued turn only when merging would exceed
        the model's text limit.
        """

        cleaned = " ".join(str(text).split())
        if not cleaned:
            return EMPTY
        now = time.monotonic() if now is None else now
        if self.is_duplicate(cleaned, new_utterance=new_utterance, now=now):
            # Providers can repeat a final segment without a fresh speech onset.
            return DUPLICATE
        self._last = (cleaned, now)
        if len(self._turns) >= self._maxsize:
            queued = self._turns[-1]
            merged = f"{queued.text} {cleaned}"
            if len(merged) <= self._max_chars:
                # Keep the original queue age. The final provider boundary
                # describes combined speech; mixed typed/speech input has none.
                eos_at = provider_eos_at if queued.provider_eos_at is not None else None
                self._turns[-1] = VoiceTurn(merged, queued.admitted_at, eos_at)
                return MERGED
            # The new speech is longer than the limit together with the stale
            # turn, so keep the newest words instead of failing the session.
            self._turns[-1] = VoiceTurn(cleaned[-self._max_chars :], now, provider_eos_at)
            return DROPPED
        self._turns.append(VoiceTurn(cleaned, now, provider_eos_at))
        self._ready.set()
        return QUEUED

    async def get(self) -> VoiceTurn:
        """Wait for and pop the oldest admitted turn."""

        while not self._turns:
            self._ready.clear()
            await self._ready.wait()
        turn = self._turns.popleft()
        self.last_wait_seconds = max(0.0, time.monotonic() - turn.admitted_at)
        # Reuse the existing measurement: one record per dispatched turn, no
        # second timer and no labels (the queue is provider- and channel-agnostic).
        voice_metrics.record_duration("voice.turn.queue_wait.duration", self.last_wait_seconds)
        if not self._turns:
            self._ready.clear()
        return turn


__all__ = [
    "DROPPED",
    "DUPLICATE",
    "EMPTY",
    "MERGED",
    "QUEUED",
    "VoiceTurn",
    "VoiceTurnQueue",
]
