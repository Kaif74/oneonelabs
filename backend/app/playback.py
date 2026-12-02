"""Per-reply playback identity and acknowledgment tracking.

A spoken reply - including the greeting - gets a unique ``playback_id``. The
browser reports ``finished`` when the last scheduled source ended naturally and
``cleared`` when playback was stopped. Acknowledgments are accepted once for a
known id; duplicates and stale ids are ignored. A delayed acknowledgment for
one reply therefore cannot affect a later reply.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass

FINISHED = "finished"
CLEARED = "cleared"
_STATUSES = frozenset({FINISHED, CLEARED})


@dataclass(frozen=True)
class PlaybackReport:
    """What the client reported for one reply."""

    status: str
    played_ms: int = 0
    position_ms: int | None = None
    confirmed_at: float = 0.0


class PlaybackTracker:
    """Bounded recent-reply tracker for one voice session."""

    def __init__(self, *, max_recent: int = 32) -> None:
        self._max_recent = max(1, max_recent)
        self._counter = 0
        self._current: str | None = None
        self._last: str | None = None
        self._recent: deque[str] = deque(maxlen=self._max_recent)
        self._acks: dict[str, PlaybackReport] = {}
        self._terminal: str | None = None
        self._terminal_event = asyncio.Event()

    @property
    def current(self) -> str | None:
        """The reply currently being synthesized/played, if any."""

        return self._current

    @property
    def last(self) -> str | None:
        """The most recently issued reply, used when playback outlives synthesis."""

        return self._last

    @property
    def terminal(self) -> str | None:
        return self._terminal

    def begin(self) -> str:
        """Start a new spoken reply and return its playback id."""

        self._counter += 1
        playback_id = f"pb{self._counter}"
        self._current = playback_id
        self._last = playback_id
        if len(self._recent) == self._max_recent:
            # The bounded deque is about to drop the oldest id.
            self._acks.pop(self._recent[0], None)
        self._recent.append(playback_id)
        return playback_id

    def finish_current(self) -> None:
        """Synthesis finished for the current reply; playback may continue."""

        self._current = None

    def confirm(
        self,
        playback_id: str,
        status: str,
        *,
        played_ms: int = 0,
        position_ms: int | None = None,
    ) -> bool:
        """Record one acknowledgment. Returns False for duplicates or unknowns."""

        if status not in _STATUSES:
            return False
        if playback_id not in self._recent:
            return False
        if playback_id in self._acks:
            return False
        self._acks[playback_id] = PlaybackReport(
            status=status,
            played_ms=max(0, played_ms),
            position_ms=position_ms,
            confirmed_at=time.monotonic(),
        )
        if self._terminal == playback_id:
            self._terminal_event.set()
        return True

    def report(self, playback_id: str) -> PlaybackReport | None:
        """Return the accepted report for a reply, if the client sent one."""

        return self._acks.get(playback_id)

    def expect_terminal(self, playback_id: str | None) -> None:
        """Wait for the terminal reply's acknowledgment before teardown."""

        self._terminal = playback_id
        if playback_id is None or playback_id in self._acks:
            self._terminal_event.set()

    async def wait_terminal(self, timeout: float) -> bool:
        """Wait for the terminal acknowledgment; ``False`` on a bounded timeout."""

        if self._terminal is None:
            return True
        try:
            await asyncio.wait_for(self._terminal_event.wait(), timeout)
            return True
        except TimeoutError:
            return False


__all__ = ["CLEARED", "FINISHED", "PlaybackReport", "PlaybackTracker"]
