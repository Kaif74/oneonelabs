"""Convert model text to speech input without changing the transcript.

``speech_text`` is a pure, stateless cleaner. ``StreamingSpeechText`` consumes
model deltas and releases *safe* spoken phrases: it prefers sentence boundaries,
falls back to clause then word boundaries, and never ends a chunk on a title,
initial, acronym, decimal, price, date or phone number.

Timing API (frozen for the coordinator's live loop):

* ``push(text) -> str`` returns safe complete text, or ``""`` while holding.
* ``finish() -> str`` flushes everything left at a turn boundary.
* ``reset()`` discards pending text (use when a turn is cancelled).
* ``deadline`` is a monotonic timestamp in seconds, or ``None`` when nothing is
  being held (so a caller can sleep until it).
* ``release_due(now) -> str`` returns a safe phrase when ``now >= deadline`` and
  ``""`` otherwise. Every call advances or clears ``deadline``, so a caller that
  polls cannot busy-loop even when there is no releasable text yet.
"""

import re
import time

VOICE_REPLY_INSTRUCTION = (
    "Write for someone listening to you. Use short, conversational sentences and answer "
    "directly. For a greeting, briefly say hello and ask how you can help. Use plain text "
    "for the spoken reply. Avoid Markdown, bullets, headings, emojis, and raw URLs. "
    "If steps are needed, explain them in natural sentences."
)

_MARKDOWN_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^\s)]+\)")
_CITATION = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*\]")
_BARE_URL = re.compile(r"(?:https?://|www\.)[^\s<>]+", re.IGNORECASE)
_LIST_MARKER = re.compile(r"(?<!\S)(?:[-+•–—]|#{1,6}|>)(?=\s|$)")
_EMOJI = re.compile(
    r"[0-9#*]\ufe0f?\u20e3"
    r"|[\u2600-\u27bf\U0001f000-\U0001faff]"
    r"[\ufe0e\ufe0f\U000e0020-\U000e007f]*(?:\u200d(?=[\u2600-\u27bf\U0001f000-\U0001faff]))?"
)
_INCOMPLETE_LINK = re.compile(r"\[[^\[\]\n]*(?:\]\([^()\n]*|\]?)\Z")
_TRAILING_LINK = re.compile(r"!?\[[^\[\]\n]*\]\([^\s()]*\)\Z")
_LAST_TOKEN = re.compile(r"\S+\Z")
_MAX_PENDING = 512
_MAX_PHRASE = 220

# Time budget before the first phrase may be released mid-sentence, and the
# budget for each following pause. Chosen so a stalled model still produces
# useful speech quickly without chopping normal sentences too aggressively.
_FIRST_PHRASE_BUDGET_SECONDS = 0.20
_PAUSE_BUDGET_SECONDS = 0.35

# Sentence-final characters. The ASCII ``.`` is handled conditionally below;
# everything else is unambiguous.
_STRONG_SENTENCE_END = frozenset("!?。！？…।॥")
_SENTENCE_PUNCT = frozenset(".!?。！？…।॥")
_CLOSERS = "\"'”’»)]}"

# Clause separators (followed by a space) are the preferred mid-sentence break.
_CLAUSE_CHARS = frozenset(",;:，、；：")

# Words a released chunk should not end on, because it reads as a sentence that
# was cut mid-thought. Compared case-insensitively against the last word with
# surrounding punctuation stripped.
_DANGLING_WORDS = frozenset(
    """
    a an the and or but nor so yet
    of to in on at for with from by as into over under about
    is are was were be been being am
    do does did has have had
    will would can could should may might must shall
    that this these those there here if when while because than then
    very just also only even still
    """.split()
)

# Tokens (without the final period, lowercase) that never end a sentence.
_ABBREVIATIONS = frozenset(
    """
    dr prof mr mrs ms mx sr jr st rev hon capt lt sgt gen col cmdr gov sen rep
    pres supt fr br msgr adv eng atty esq phd md dds dvm rn jd ba ma bsc msc
    vs etc fig vol pp ca approx dept est min max avg inc ltd co corp govt univ
    asst assoc bk ch sec para ref al cf ibid viz resp tel ext
    jan feb mar apr jun jul aug sep sept oct nov dec
    mon tue tues wed thu thur thurs fri sat sun
    डॉ डा प्रो श्री
    """.split()
)


def speech_text(text: str) -> str:
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _CITATION.sub("", text)
    text = _BARE_URL.sub("", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"\\([\\*`_#>\[\]~-])", r"\1", text)
    text = _LIST_MARKER.sub("", text)
    text = re.sub(r"[*`]+|~~+|(?<!\w)_+|_+(?!\w)", "", text)
    return re.sub(r"\s+", " ", text)


def _period_ends_sentence(text: str, index: int) -> bool:
    """Return True when the ``.`` at *index* ends a sentence.

    A period is protected (not a boundary) when it closes a decimal, an
    initial, an acronym such as ``U.S.A.``/``a.m.``/``e.g.``, or a title or
    other known abbreviation. A trailing period after a number, date, phone
    number or price is a real sentence end.
    """
    if index <= 0:
        return False
    before = text[index - 1]
    after = text[index + 1] if index + 1 < len(text) else ""
    if before.isdigit() and after.isdigit():
        return False  # decimal, e.g. 5.50

    start = index
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    core = text[start:index]
    if "." in core:
        segments = [seg for seg in core.split(".") if seg]
        if segments and all(seg.isalpha() and len(seg) <= 3 for seg in segments):
            return False  # acronym or a.m. / e.g. / U.S.A.

    if len(core) <= 1 and core.isalpha():
        return False  # initial such as J.

    if core.lower() in _ABBREVIATIONS:
        return False

    return True


def _sentence_end(text: str) -> int:
    """Return the index just past the first safe sentence end, or 0."""
    n = len(text)
    i = 0
    while i < n:
        if text[i] not in _SENTENCE_PUNCT:
            i += 1
            continue
        j = i
        strong = False
        while j < n and text[j] in _SENTENCE_PUNCT:
            if text[j] in _STRONG_SENTENCE_END:
                strong = True
            j += 1
        if j - i >= 2:
            strong = True  # "..." / "!!" runs
        k = j
        while k < n and text[k] in _CLOSERS:
            k += 1
        if not strong:
            if k < n and not text[k].isspace():
                i = j
                continue
            if not _period_ends_sentence(text, j - 1):
                i = j
                continue
            # A period followed by a lowercase word is an abbreviation or an
            # acronym the list does not know about: keep holding.
            m = k
            while m < n and text[m].isspace():
                m += 1
            if m < n and text[m].islower():
                i = j
                continue
        return k
    return 0


def _include_spaces(text: str, index: int) -> int:
    while index < len(text) and text[index] == " ":
        index += 1
    return index


def _word_cuts(text: str) -> list[int]:
    cuts: list[int] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == " ":
            j = i
            while j < n and text[j] == " ":
                j += 1
            cuts.append(j)
            i = j
        else:
            i += 1
    return cuts


def _releasable(chunk: str) -> bool:
    """True when *chunk* can be spoken on its own without sounding chopped."""
    stripped = chunk.rstrip()
    if not stripped:
        return False
    if stripped.endswith(".") and not _period_ends_sentence(stripped, len(stripped) - 1):
        return False
    word = stripped.split()[-1].strip(".,;:!?()[]{}\"'“”‘’—–")
    return word.lower() not in _DANGLING_WORDS


def _safe_cut(text: str, cap: int) -> int:
    """Pick the largest releasable clause then word boundary at or below *cap*."""
    clause = [
        i + 1
        for i, ch in enumerate(text[:cap])
        if ch in _CLAUSE_CHARS and i + 1 < len(text) and text[i + 1] == " "
    ]
    for position in sorted(set(clause), reverse=True):
        if position <= cap and _releasable(text[:position]):
            return _include_spaces(text, position)
    words = sorted({c for c in _word_cuts(text) if c <= cap}, reverse=True)
    for position in words:
        if _releasable(text[:position]):
            return position
    return 0


def _release_index(text: str, limit: int) -> int:
    end = _sentence_end(text)
    if end and end <= max(limit, _MAX_PHRASE):
        return _include_spaces(text, end)
    if len(text) < limit:
        return 0
    return _safe_cut(text, limit)


def _timed_release_index(text: str) -> int:
    """Index for a deadline release: earliest safe sentence, else a bounded chunk."""
    end = _sentence_end(text)
    if end and end <= _MAX_PHRASE:
        return _include_spaces(text, end)
    return _safe_cut(text, min(len(text), _MAX_PHRASE))


class StreamingSpeechText:
    """Collect clean speech phrases across model deltas."""

    def __init__(
        self,
        *,
        clock=time.monotonic,
        first_phrase_budget: float = _FIRST_PHRASE_BUDGET_SECONDS,
        pause_budget: float = _PAUSE_BUDGET_SECONDS,
    ) -> None:
        self._pending = ""
        self._buffer = ""
        self._clock = clock
        self._first_phrase_budget = first_phrase_budget
        self._pause_budget = pause_budget
        self._deadline: float | None = None
        self._released = False

    @property
    def deadline(self) -> float | None:
        """Monotonic time when ``release_due`` should next run, or ``None``."""
        return self._deadline

    def _take_clean_text(self, text: str) -> str:
        self._pending += text
        end = len(self._pending)
        for pattern in (_LAST_TOKEN, _INCOMPLETE_LINK, _TRAILING_LINK):
            match = pattern.search(self._pending)
            if match and end - match.start() <= _MAX_PENDING:
                end = min(end, match.start())
        ready, self._pending = self._pending[:end], self._pending[end:]
        return speech_text(ready)

    def _hold(self, now: float) -> None:
        if not (self._buffer or self._pending):
            self._deadline = None
            return
        budget = self._pause_budget if self._released else self._first_phrase_budget
        self._deadline = now + budget

    def _note_release(self, now: float) -> None:
        self._released = True
        self._hold(now)

    def push(self, text: str) -> str:
        """Collect spoken text until a sentence or a long phrase is ready."""
        self._buffer += self._take_clean_text(text)
        now = self._clock()
        index = _release_index(self._buffer, _MAX_PHRASE)
        if not index:
            self._hold(now)
            return ""
        ready, self._buffer = self._buffer[:index], self._buffer[index:]
        self._note_release(now)
        return ready

    def release_due(self, now: float | None = None) -> str:
        """Release a safe phrase once the time budget expires.

        Returns ``""`` (and still advances or clears the deadline) when there is
        nothing safe to say yet, so polling callers cannot spin.
        """
        if now is None:
            now = self._clock()
        if self._deadline is None or now < self._deadline:
            return ""
        index = _timed_release_index(self._buffer)
        if not index:
            # Nothing safely releasable (e.g. one long unbroken token): wait,
            # but move the deadline so the caller does not busy-loop.
            self._deadline = now + self._pause_budget
            return ""
        ready, self._buffer = self._buffer[:index], self._buffer[index:]
        self._note_release(now)
        return ready

    def finish(self) -> str:
        ready = self._buffer + speech_text(self._pending)
        self.reset()
        return ready

    def reset(self) -> None:
        """Discard all held text and timing state.

        Call when a turn is cancelled so pending speech cannot leak into the
        next reply.
        """
        self._buffer = self._pending = ""
        self._deadline = None
        self._released = False
