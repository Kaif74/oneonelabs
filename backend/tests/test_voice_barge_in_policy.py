"""Shared caller-speech policy used by both Nova and Flux barge-in paths."""

from __future__ import annotations

import pytest

from app.voice_barge_in import (
    ACKNOWLEDGE,
    HOLD,
    IGNORE,
    INTERRUPT,
    CallerSpeechPolicy,
    is_deliberate_interim,
    is_stop_request,
    transcript_overlap,
)


def observe(policy: CallerSpeechPolicy, text: str, **overrides):
    options = {
        "final": False,
        "end_of_utterance": False,
        "playback_active": True,
        "assistant_text": "",
        "now": 100.0,
    }
    options.update(overrides)
    return policy.observe(text, **options)


@pytest.mark.parametrize(
    "text",
    ["stop", "Stop!", "wait", "wait a second", "hold on", "रुको", "बंद करो"],
)
def test_stop_and_wait_always_interrupt(text: str):
    policy = CallerSpeechPolicy()
    decision = observe(policy, text, final=True, end_of_utterance=True)
    assert decision.action == INTERRUPT
    assert decision.interrupt is True
    assert decision.enqueue is True


def test_stop_interrupts_even_without_active_playback():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy, "wait", final=False, playback_active=False
    )
    assert decision.interrupt is True
    assert decision.enqueue is False


@pytest.mark.parametrize("text", ["ok", "mm-hmm", "yeah", "हाँ", "ठीक है"])
def test_backchannel_during_playback_is_acknowledged_not_admitted(text: str):
    policy = CallerSpeechPolicy()
    decision = observe(policy, text, final=True, end_of_utterance=True)
    assert decision.action == ACKNOWLEDGE
    assert decision.acknowledge is True
    assert decision.interrupt is False
    assert decision.enqueue is False


def test_backchannel_without_playback_is_a_normal_turn():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy, "yes", final=True, end_of_utterance=True, playback_active=False
    )
    assert decision.enqueue is True
    assert decision.interrupt is False


def test_yes_answers_a_question_instead_of_being_a_backchannel():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy,
        "yes",
        final=True,
        end_of_utterance=True,
        assistant_text="Would you like me to book the pool slot?",
    )
    assert decision.interrupt is True
    assert decision.enqueue is True


def test_yes_stays_a_backchannel_mid_statement():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy,
        "yes",
        final=True,
        end_of_utterance=True,
        assistant_text="The pool closes at nine and opens at six.",
    )
    assert decision.action == ACKNOWLEDGE
    assert decision.enqueue is False


def test_filler_stays_a_backchannel_during_a_question():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy,
        "mm-hmm",
        final=True,
        end_of_utterance=True,
        assistant_text="Would you like me to book the pool slot?",
    )
    assert decision.action == ACKNOWLEDGE


def test_hindi_yes_answers_a_hindi_question():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy,
        "हाँ",
        final=True,
        end_of_utterance=True,
        assistant_text="क्या आप बुक करना चाहेंगे?",
    )
    assert decision.interrupt is True
    assert decision.enqueue is True


def test_short_reply_overlap_is_treated_as_echo():
    policy = CallerSpeechPolicy()
    assistant = "The pool closes at nine and opens at six tomorrow."
    decision = observe(
        policy,
        "pool closes at nine",
        final=True,
        end_of_utterance=True,
        assistant_text=assistant,
    )
    assert decision.action == IGNORE
    assert decision.interrupt is False
    assert decision.enqueue is False


def test_long_quote_is_still_a_caller_turn():
    policy = CallerSpeechPolicy()
    assistant = "The pool closes at nine and opens at six tomorrow."
    decision = observe(
        policy,
        "you said the pool closes at nine but what about tomorrow morning",
        final=True,
        end_of_utterance=True,
        assistant_text=assistant,
    )
    assert decision.interrupt is True
    assert decision.enqueue is True


def test_overlap_helper_ignores_unrelated_speech():
    assert transcript_overlap("what time is it", "the pool closes at nine") == 0.0


def test_stable_interim_interrupts_only_after_a_repeat():
    policy = CallerSpeechPolicy()
    first = observe(policy, "what", now=100.0)
    assert first.action == HOLD

    second = observe(policy, "what time", now=100.2)
    assert second.action == INTERRUPT
    assert second.interrupt is True
    assert second.enqueue is False


def test_stale_candidate_is_held_again():
    policy = CallerSpeechPolicy(hold_seconds=0.3)
    assert observe(policy, "what", now=100.0).action == HOLD
    decision = observe(policy, "what time", now=100.5)
    assert decision.action == HOLD


def test_final_interrupts_and_admits_only_at_utterance_end():
    policy = CallerSpeechPolicy()
    segment = observe(policy, "what time does the pool close", final=True)
    assert segment.interrupt is True
    assert segment.enqueue is False

    utterance = observe(
        policy,
        "what time does the pool close",
        final=True,
        end_of_utterance=True,
    )
    assert utterance.interrupt is True
    assert utterance.enqueue is True


def test_acoustic_tail_holds_until_the_final():
    policy = CallerSpeechPolicy(tail_seconds=0.3)
    held = observe(
        policy,
        "nine",
        playback_active=False,
        playback_ended_at=99.9,
        now=100.0,
    )
    assert held.action == HOLD

    final = observe(
        policy,
        "bye",
        final=True,
        end_of_utterance=True,
        playback_active=False,
        playback_ended_at=99.9,
        now=100.0,
    )
    assert final.action == INTERRUPT
    assert final.enqueue is True


def test_acoustic_tail_echo_is_still_rejected_by_overlap():
    policy = CallerSpeechPolicy(tail_seconds=0.3)
    final = observe(
        policy,
        "closes at nine",
        final=True,
        end_of_utterance=True,
        playback_active=False,
        playback_ended_at=99.9,
        assistant_text="The pool closes at nine.",
        now=100.0,
    )
    assert final.action == IGNORE
    assert final.enqueue is False


def test_no_playback_admits_the_final_turn():
    policy = CallerSpeechPolicy()
    decision = observe(
        policy,
        "what time does the pool close",
        final=True,
        end_of_utterance=True,
        playback_active=False,
    )
    assert decision.interrupt is False
    assert decision.enqueue is True


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", False),
        ("um", False),
        ("ok", False),
        ("wait", True),
        ("what did", True),
    ],
)
def test_deliberate_interim_compatibility(text: str, expected: bool):
    assert is_deliberate_interim(text) is expected


def test_stop_helper_normalizes_punctuation():
    assert is_stop_request("  Stop! ") is True
    assert is_stop_request("stop the music") is False
