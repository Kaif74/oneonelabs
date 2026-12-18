"""Bounded turn admission for voice sessions."""

from __future__ import annotations

import asyncio

import pytest

from app.voice_turns import (
    DROPPED,
    DUPLICATE,
    EMPTY,
    MERGED,
    QUEUED,
    VoiceTurnQueue,
)


def test_admits_and_returns_turns_in_order():
    async def run():
        queue = VoiceTurnQueue(maxsize=2)
        assert queue.admit("first") == QUEUED
        assert queue.admit("second") == QUEUED
        assert (await queue.get()).text == "first"
        assert (await queue.get()).text == "second"
        assert len(queue) == 0

    asyncio.run(run())


def test_repeated_text_in_the_queue_is_a_duplicate():
    async def run():
        queue = VoiceTurnQueue(maxsize=3)
        assert queue.admit("book the pool") == QUEUED
        assert queue.admit("book the pool") == DUPLICATE
        assert len(queue) == 1

    asyncio.run(run())


def test_repeated_provider_final_within_the_window_is_a_duplicate():
    async def run():
        queue = VoiceTurnQueue(maxsize=3, dedupe_seconds=1.0)
        assert queue.admit("yes please", now=100.0) == QUEUED
        assert queue.admit("yes please", now=100.4) == DUPLICATE
        assert (await queue.get()).text == "yes please"
        assert queue.admit("yes please", now=102.0) == QUEUED

    asyncio.run(run())


def test_full_queue_merges_the_newest_speech():
    async def run():
        queue = VoiceTurnQueue(maxsize=2)
        assert queue.admit("what time", now=100.0) == QUEUED
        assert queue.admit("does it close", now=100.1) == QUEUED
        assert queue.admit("and tomorrow", now=100.2) == MERGED
        assert (await queue.get()).text == "what time"
        assert (await queue.get()).text == "does it close and tomorrow"

    asyncio.run(run())


def test_fresh_speech_can_repeat_the_previous_words():
    async def run():
        queue = VoiceTurnQueue(maxsize=2, dedupe_seconds=1.0)
        assert queue.admit("yes", now=100.0) == QUEUED
        assert queue.admit("yes", now=100.1) == DUPLICATE
        assert queue.admit("yes", new_utterance=True, now=100.2) == QUEUED
        assert (await queue.get()).text == "yes"
        assert (await queue.get()).text == "yes"
        assert queue.admit("yes", now=100.3) == DUPLICATE

    asyncio.run(run())


def test_merge_over_the_text_limit_keeps_the_newest_words():
    async def run():
        queue = VoiceTurnQueue(maxsize=1, max_chars=12)
        assert queue.admit("first question", now=100.0) == QUEUED
        assert queue.admit("second one", now=100.1) == DROPPED
        assert (await queue.get()).text == "second one"

    asyncio.run(run())


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_blank_text_is_not_admitted(text: str):
    queue = VoiceTurnQueue()
    assert queue.admit(text) == EMPTY
    assert len(queue) == 0


def test_whitespace_is_normalized():
    async def run():
        queue = VoiceTurnQueue()
        assert queue.admit("  book   the\npool ") == QUEUED
        assert (await queue.get()).text == "book the pool"

    asyncio.run(run())


def test_get_waits_for_the_next_admission():
    async def run():
        queue = VoiceTurnQueue()
        pending = asyncio.create_task(queue.get())
        await asyncio.sleep(0)
        assert not pending.done()
        queue.admit("hello")
        assert (await asyncio.wait_for(pending, timeout=1)).text == "hello"

    asyncio.run(run())


def test_queue_age_is_recorded_at_dispatch():
    async def run():
        queue = VoiceTurnQueue()
        queue.admit("hello")
        await asyncio.sleep(0.02)
        assert (await queue.get()).text == "hello"
        assert queue.last_wait_seconds >= 0.01

    asyncio.run(run())


def test_duplicate_does_not_replace_the_admitted_provider_boundary():
    async def run():
        queue = VoiceTurnQueue()
        assert queue.admit("hello", now=100.0, provider_eos_at=99.5) == QUEUED
        assert queue.admit("hello", now=100.1, provider_eos_at=100.0) == DUPLICATE
        turn = await queue.get()
        assert (turn.text, turn.admitted_at, turn.provider_eos_at) == ("hello", 100.0, 99.5)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("first_eos", "second_eos", "expected_eos"),
    [(99.5, 100.5, 100.5), (None, 100.5, None), (99.5, None, None)],
)
def test_merge_preserves_queue_age_and_uses_eos_only_for_combined_speech(
    first_eos, second_eos, expected_eos
):
    async def run():
        queue = VoiceTurnQueue(maxsize=1)
        assert queue.admit("first", now=100.0, provider_eos_at=first_eos) == QUEUED
        assert queue.admit("second", now=101.0, provider_eos_at=second_eos) == MERGED
        turn = await queue.get()
        assert (turn.text, turn.admitted_at, turn.provider_eos_at) == (
            "first second", 100.0, expected_eos
        )

    asyncio.run(run())


def test_replaced_input_uses_only_the_replacement_timing():
    async def run():
        queue = VoiceTurnQueue(maxsize=1, max_chars=12)
        assert queue.admit("first words", now=100.0, provider_eos_at=99.5) == QUEUED
        assert queue.admit("second word", now=101.0) == DROPPED
        turn = await queue.get()
        assert (turn.text, turn.admitted_at, turn.provider_eos_at) == ("second word", 101.0, None)

    asyncio.run(run())
