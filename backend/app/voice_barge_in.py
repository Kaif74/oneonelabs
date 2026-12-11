"""Shared decision for caller speech that overlaps an assistant reply.

Nova interims/finals and Flux turn events all ask this policy the same question:
does the caller's speech cancel the reply, get held as an ambiguous candidate,
count as a backchannel acknowledgment, or become a new turn? Keeping one policy
avoids the two providers drifting apart on echo rejection and barge-in.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

IGNORE = "ignore"
ACKNOWLEDGE = "acknowledge"
HOLD = "hold"
INTERRUPT = "interrupt"

#: Bounded set of interruption decision labels. These are the only values ever
#: recorded on ``voice.interruptions``; an unexpected source degrades to
#: ``explicit_request`` so the label set stays finite.
INTERRUPTION_DECISIONS: frozenset[str] = frozenset(
    {"explicit_request", "caller_interim", "caller_final", "user_message", "ownership_loss"}
)

_SOURCE_TO_DECISION: dict[str, str] = {
    "interrupt_request": "explicit_request",
    "caller_interim": "caller_interim",
    "caller_final": "caller_final",
    "user_message": "user_message",
    "ownership_loss": "ownership_loss",
}


def interruption_decision_label(source: str | None) -> str:
    """Map an internal interrupt source to a bounded decision label.

    Unknown values (including ``None``) fall back to ``explicit_request`` so a
    hostile or future caller can never widen the metric's label cardinality.
    """

    return _SOURCE_TO_DECISION.get((source or "").strip().lower(), "explicit_request")


# "stop" and "wait" are commands even when they are short.
_STOP_PHRASES = frozenset(
    {
        "stop",
        "stop it",
        "stop now",
        "stop please",
        "please stop",
        "wait",
        "wait a second",
        "wait a moment",
        "wait please",
        "hold on",
        "hold on a second",
        "cancel",
        "cancel that",
        "quiet",
        "be quiet",
        "shut up",
        "no wait",
        "wait wait",
        "रुको",
        "रुकिए",
        "रुक जाओ",
        "ठहरो",
        "ठहरिए",
        "बंद करो",
        "एक सेकंड रुको",
    }
)

_BACKCHANNELS = frozenset(
    {
        "ok",
        "okay",
        "k",
        "yeah",
        "yep",
        "yes",
        "yup",
        "no",
        "nope",
        "mm",
        "mhm",
        "mhmm",
        "mm-hmm",
        "mm-hm",
        "hmm",
        "huh",
        "uh",
        "uhhuh",
        "uh-huh",
        "uh huh",
        "mmhm",
        "right",
        "sure",
        "thanks",
        "thank you",
        "hi",
        "hello",
        "हाँ",
        "हां",
        "जी",
        "जी हाँ",
        "ठीक",
        "ठीक है",
        "अच्छा",
        "हम्म",
    }
)

_MIN_BARGE_IN_CHARS = 3
_WORD = re.compile(r"[a-z0-9\u0900-\u097f]+")
_OVERLAP_WORDS = 40
_ANSWER_WORDS = frozenset(
    {
        "ok",
        "okay",
        "yes",
        "yeah",
        "yep",
        "yup",
        "no",
        "nope",
        "sure",
        "right",
        "हाँ",
        "हां",
        "जी",
        "नहीं",
    }
)
_QUESTION_PHRASES = (
    "would you",
    "do you",
    "can you",
    "shall i",
    "should i",
    "is that",
    "are you",
    "did you",
    "have you",
    "how about",
    "what about",
    "क्या",
    "चाहेंगे",
    "चाहिए",
)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().strip(".!?,").lower())


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def is_deliberate_interim(text: str) -> bool:
    """Whether an interim transcript is deliberate enough to stop the reply."""

    cleaned = _normalize(text)
    return len(cleaned) >= _MIN_BARGE_IN_CHARS and cleaned not in _BACKCHANNELS


def is_stop_request(text: str) -> bool:
    """Whether the caller explicitly asked the assistant to stop or wait."""

    return _normalize(text) in _STOP_PHRASES


def transcript_overlap(text: str, assistant_text: str) -> float:
    """Fraction of the caller's significant words already in the reply.

    A high overlap with a short caller fragment is the signature of the
    assistant's own audio being transcribed back through the microphone. Long
    caller turns are never treated as echo even when they quote the reply.
    """

    caller = _words(text)
    if not caller:
        return 0.0
    spoken = set(_words(assistant_text)[-_OVERLAP_WORDS:])
    if not spoken:
        return 0.0
    matched = sum(1 for word in caller if word in spoken)
    return matched / len(caller)


def reply_is_question(assistant_text: str) -> bool:
    """Whether the reply's recent speech is asking the caller something.

    A short "yes" is a backchannel when the agent is mid-statement, but it is a
    real answer when the agent has just asked a question.
    """

    tail = assistant_text.strip()[-200:].lower()
    if not tail:
        return False
    if "?" in tail or "¿" in tail:
        return True
    return any(phrase in tail for phrase in _QUESTION_PHRASES)


_PHRASE_BOUNDARY = re.compile(r"(?<=[.!?।,;:])\s+")


def split_phrases(text: str) -> list[str]:
    """Split spoken text at sentence and clause boundaries."""

    return [phrase for phrase in _PHRASE_BOUNDARY.split(text.strip()) if phrase]


def heard_prefix(text: str, *, played_ms: int, total_ms: int) -> str:
    """Approximate the part of a spoken reply the caller actually heard.

    The cut lands on a phrase boundary at or before the played fraction so the
    caller is never credited with a phrase only partly heard.
    """

    if total_ms <= 0 or played_ms <= 0:
        return ""
    if played_ms >= total_ms:
        return text.strip()
    phrases = split_phrases(text)
    total_chars = sum(len(phrase) for phrase in phrases)
    if total_chars <= 0:
        return ""
    budget = (played_ms / total_ms) * total_chars
    kept: list[str] = []
    used = 0
    for phrase in phrases:
        if used + len(phrase) > budget:
            break
        kept.append(phrase)
        used += len(phrase)
    return " ".join(kept).strip()


def delivery_note(
    text: str,
    *,
    played_ms: int,
    total_ms: int,
    uncertain: bool = False,
    synthesis_complete: bool = True,
) -> str | None:
    """Describe the interrupted playback as conversation data."""

    if not synthesis_complete and played_ms > 0:
        return (
            "The previous spoken reply was interrupted before synthesis finished. "
            "The portion heard is unknown."
        )
    if synthesis_complete and total_ms > 0 and played_ms >= total_ms:
        if uncertain:
            return "The previous spoken reply was interrupted. The portion heard is unknown."
        return None
    prefix = heard_prefix(text, played_ms=played_ms, total_ms=total_ms)
    marker = "approximately " if uncertain else ""
    if not prefix:
        return "The previous spoken reply was interrupted before any complete phrase played."
    return f'The previous spoken reply was interrupted. The caller heard {marker}up to: "{prefix}"'


@dataclass(frozen=True)
class SpeechDecision:
    """One policy result, used for both cancellation and turn admission."""

    action: str
    interrupt: bool = False
    enqueue: bool = False
    acknowledge: bool = False
    reason: str = ""

    @property
    def hold(self) -> bool:
        return self.action == HOLD


class CallerSpeechPolicy:
    """Decide what caller speech means while a reply may still be playing."""

    def __init__(
        self,
        *,
        hold_seconds: float = 0.45,
        tail_seconds: float = 0.30,
        echo_overlap: float = 0.85,
        echo_words: int = 4,
    ) -> None:
        self._hold_seconds = max(0.0, hold_seconds)
        self._tail_seconds = max(0.0, tail_seconds)
        self._echo_overlap = echo_overlap
        self._echo_words = echo_words
        self._candidate = ""
        self._candidate_at = 0.0

    def reset(self) -> None:
        """Forget a held interim at an utterance boundary."""

        self._candidate = ""
        self._candidate_at = 0.0

    def observe(
        self,
        text: str,
        *,
        final: bool,
        end_of_utterance: bool,
        playback_active: bool,
        playback_ended_at: float | None = None,
        assistant_text: str = "",
        now: float | None = None,
    ) -> SpeechDecision:
        """Classify one transcript update.

        ``final`` means the provider will not revise this segment.
        ``end_of_utterance`` means the caller has finished the turn and the text
        may be admitted as a new turn.
        """

        now = time.monotonic() if now is None else now
        cleaned = _normalize(text)
        if not cleaned:
            if end_of_utterance:
                self.reset()
            return SpeechDecision(IGNORE, reason="empty")

        if is_stop_request(cleaned):
            self.reset()
            return SpeechDecision(
                INTERRUPT,
                interrupt=True,
                enqueue=end_of_utterance,
                reason="stop request",
            )

        if not playback_active:
            in_tail = (
                playback_ended_at is not None
                and 0 <= now - playback_ended_at <= self._tail_seconds
            )
            if not in_tail:
                self.reset()
                return SpeechDecision(
                    IGNORE,
                    enqueue=end_of_utterance,
                    reason="no playback",
                )

        if cleaned in _BACKCHANNELS:
            if cleaned in _ANSWER_WORDS and reply_is_question(assistant_text):
                # "yes"/"no" while the agent is asking a question is an answer,
                # not a backchannel.
                self.reset()
                return SpeechDecision(
                    INTERRUPT,
                    interrupt=True,
                    enqueue=end_of_utterance,
                    reason="answer to question",
                )
            self.reset()
            return SpeechDecision(
                ACKNOWLEDGE,
                acknowledge=True,
                reason="backchannel",
            )

        caller_words = _words(cleaned)
        if (
            len(caller_words) <= self._echo_words
            and transcript_overlap(cleaned, assistant_text) >= self._echo_overlap
        ):
            self.reset()
            return SpeechDecision(IGNORE, reason="reply echo")

        # Speech right after the reply's estimated end may be the acoustic tail
        # of the assistant's own last word; hold the interim until the final or
        # until the caller says more. A final is not discarded on timing alone:
        # an unrelated short answer ("bye") is still a real turn. Echo is caught
        # by the transcript-overlap check above.
        if (
            not final
            and playback_ended_at is not None
            and 0 <= now - playback_ended_at <= self._tail_seconds
        ):
            return SpeechDecision(HOLD, reason="acoustic tail")

        if final:
            self.reset()
            return SpeechDecision(
                INTERRUPT,
                interrupt=True,
                enqueue=end_of_utterance,
                reason="final caller speech",
            )

        if not is_deliberate_interim(cleaned):
            return SpeechDecision(HOLD, reason="short interim")

        candidate_fresh = (
            bool(self._candidate)
            and now - self._candidate_at <= self._hold_seconds
        )
        if candidate_fresh and (
            cleaned.startswith(self._candidate)
            or self._candidate.startswith(cleaned)
        ):
            # The hypothesis stayed stable across two updates, so stop the reply
            # before waiting for the provider's slower final transcript.
            self.reset()
            return SpeechDecision(
                INTERRUPT,
                interrupt=True,
                reason="stable interim",
            )

        self._candidate = cleaned
        self._candidate_at = now
        return SpeechDecision(HOLD, reason="held interim")


__all__ = [
    "ACKNOWLEDGE",
    "HOLD",
    "IGNORE",
    "INTERRUPT",
    "INTERRUPTION_DECISIONS",
    "CallerSpeechPolicy",
    "SpeechDecision",
    "delivery_note",
    "heard_prefix",
    "interruption_decision_label",
    "is_deliberate_interim",
    "is_stop_request",
    "reply_is_question",
    "split_phrases",
    "transcript_overlap",
]
