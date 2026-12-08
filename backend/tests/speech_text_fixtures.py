"""Shared fixtures for the speech-text phrasing tests (Track D).

The cases here are synthetic. They exist so the split-after-"Dr." regression and
its neighbours (titles, initials, decimals, prices, dates, phone numbers, Hindi
punctuation, links, emoji and Markdown) are exercised with identical data both by
the unit tests and by the timing/request-count measurement helpers below.
"""

from __future__ import annotations

from dataclasses import dataclass

# --- Boundary cases -------------------------------------------------------
#
# ``source`` is the raw model text. ``must_not_split_after`` lists fragments the
# streamer must never end a released chunk with (the boundary directly after the
# fragment would separate a title/initial/number from what follows it).
# ``spoken`` is the expected cleaned spoken text (defaults to ``speech_text``).


@dataclass(frozen=True)
class BoundaryCase:
    name: str
    source: str
    must_not_split_after: tuple[str, ...] = ()
    chunkings: tuple[tuple[str, ...], ...] = ()


def _split_chunks(source: str) -> tuple[str, ...]:
    """Split a source string into single characters for the hardest stream."""
    return tuple(source)


BOUNDARY_CASES: tuple[BoundaryCase, ...] = (
    BoundaryCase(
        name="title_dr",
        source="Your appointment is with Dr. Patel at 9 a.m. on Tuesday.",
        must_not_split_after=("Dr.", "with Dr.", "9 a.m.", "a.m."),
    ),
    BoundaryCase(
        name="title_prof",
        source="Meet Prof. Rao tomorrow.",
        must_not_split_after=("Prof.",),
    ),
    BoundaryCase(
        name="title_mixed",
        source="Dr. Smith and Mrs. Jones called Mr. Patel.",
        must_not_split_after=("Dr.", "Mrs.", "Mr."),
    ),
    BoundaryCase(
        name="initials",
        source="Ask J. R. R. Tolkien or A. B. C. Dutt.",
        must_not_split_after=("J.", "R.", "Tolkien", "A.", "B.", "C."),
    ),
    BoundaryCase(
        name="decimal",
        source="Pi is about 3.14159 today.",
        must_not_split_after=("3.",),
    ),
    BoundaryCase(
        name="price",
        source="It costs $5.50 including tax.",
        must_not_split_after=("$5.",),
    ),
    BoundaryCase(
        name="price_sentence_end",
        source="It costs $5.50. Then tax applies.",
        must_not_split_after=("$5.",),
    ),
    BoundaryCase(
        name="date_slash",
        source="On 12/06/2026 we meet.",
        must_not_split_after=("12/",),
    ),
    BoundaryCase(
        name="date_iso",
        source="The date is 2026-12-06 this year.",
        must_not_split_after=("2026-",),
    ),
    BoundaryCase(
        name="phone",
        source="Call (555) 123-4567 today.",
        must_not_split_after=("(555)", "123-4567"),
    ),
    BoundaryCase(
        name="phone_dashes",
        source="Dial 1-800-555-0100 for help.",
        must_not_split_after=("1-800-555-0100",),
    ),
    BoundaryCase(
        name="hindi_danda",
        source="नमस्ते। यह एक वाक्य है। दूसरा वाक्य।",
        must_not_split_after=(),
    ),
    BoundaryCase(
        name="hindi_abbrev",
        source="डॉ. शर्मा कल आएंगे। फिर मिलेंगे।",
        must_not_split_after=("डॉ.",),
    ),
    BoundaryCase(
        name="link_markdown",
        source="See the [setup guide](https://example.com/a.b) for details.",
        must_not_split_after=(),
    ),
    BoundaryCase(
        name="link_bare",
        source="Visit https://example.com/a.b now.",
        must_not_split_after=(),
    ),
    BoundaryCase(
        name="emoji",
        source="Hello 🙏🏽 world. Next sentence.",
        must_not_split_after=(),
    ),
    BoundaryCase(
        name="markdown_bold",
        source="Reset your **password** now. Then sign in.",
        must_not_split_after=("**password**",),
    ),
    BoundaryCase(
        name="ellipsis",
        source="Wait... then continue.",
        must_not_split_after=(),
    ),
    BoundaryCase(
        name="quote_end",
        source="He said “go.” Then left.",
        must_not_split_after=(),
    ),
)


# Additional (source, chunks) pairs used to prove that token boundaries do not
# change the released content. ``__whole__`` means one delta, ``__chars__`` means
# one delta per character.
CHUNKINGS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Your appointment is with Dr. Patel at 9 a.m. on Tuesday.",
        ("__whole__",),
    ),
    (
        "Your appointment is with Dr. Patel at 9 a.m. on Tuesday.",
        ("__chars__",),
    ),
    (
        "Your appointment is with Dr. Patel at 9 a.m. on Tuesday.",
        ("Your ", "appointment is ", "with Dr", ". Patel at ", "9 a", ".m. on Tuesday."),
    ),
    (
        "Your appointment is with Dr. Patel at 9 a.m. on Tuesday.",
        ("Your appointment is with Dr. Patel at 9 a", ".m. on Tuesday."),
    ),
    ("It costs $5.50. Then tax applies.", ("It costs $5.", "50. Then tax applies. ")),
    ("Ask J. R. R. Tolkien or A. B. C. Dutt.", ("Ask J. R", ". R. Tolkien or A. B. C", ". Dutt.")),
    ("नमस्ते। यह एक वाक्य है। दूसरा वाक्य।", ("नमस्ते", "। यह एक वाक्य है", "। दूसरा वाक्य।")),
)


def expand_chunks(source: str, chunks: tuple[str, ...]) -> list[str]:
    if chunks == ("__whole__",):
        return [source]
    if chunks == ("__chars__",):
        return list(source)
    return list(chunks)


# --- Simulated timing harness --------------------------------------------


class FakeClock:
    """Monotonic-like clock advanced explicitly by the simulated model."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


@dataclass
class StreamResult:
    chunks: list[str]
    first_phrase_seconds: float | None
    requests: int
    spoken: str

    @property
    def first_phrase_ms(self) -> float | None:
        if self.first_phrase_seconds is None:
            return None
        return round(self.first_phrase_seconds * 1000, 2)


def simulate_stream(
    formatter,
    clock: FakeClock,
    schedule: list[tuple[float, str]],
    *,
    poll: float = 0.02,
    trailing_stall: float = 0.0,
) -> StreamResult:
    """Feed (delay, text) deltas to *formatter*, calling ``release_due`` while
    the model is stalled.

    Between two deltas we step the clock in ``poll`` increments and let the
    coordinator's timer path (``release_due``) drain any expired deadline. This
    models a slow model that produces no token while the timer fires.
    ``trailing_stall`` models the model going quiet after its last delta.
    """
    started = clock.now
    chunks: list[str] = []
    first_phrase: float | None = None
    requests = 0

    def emit(piece: str) -> None:
        nonlocal first_phrase, requests
        if piece.strip():
            chunks.append(piece)
            requests += 1
            if first_phrase is None:
                first_phrase = clock.now - started

    for delay, text in schedule:
        target = clock.now + delay
        while clock.now < target:
            step = min(poll, target - clock.now)
            clock.advance(step)
            emit(formatter.release_due(clock.now))
        emit(formatter.push(text))
    if trailing_stall > 0:
        target = clock.now + trailing_stall
        while clock.now < target:
            step = min(poll, target - clock.now)
            clock.advance(step)
            emit(formatter.release_due(clock.now))
    emit(formatter.finish())
    spoken = " ".join("".join(chunks).split())
    return StreamResult(
        chunks=chunks,
        first_phrase_seconds=first_phrase,
        requests=requests,
        spoken=spoken,
    )
