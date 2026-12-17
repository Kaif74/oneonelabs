import pytest
from speech_text_fixtures import (
    BOUNDARY_CASES,
    CHUNKINGS,
    FakeClock,
    expand_chunks,
    simulate_stream,
)

from app.speech_text import StreamingSpeechText, speech_text


@pytest.mark.parametrize(
    ("source", "spoken"),
    [
        (r"- \*\*Reset your password\*\* 😊", "Reset your password"),
        ("## नमस्ते 👩🏽‍💻", "नमस्ते"),
        ("[Setup guide](https://example.com) [12, 13]", "Setup guide"),
        (
            "Call 1-800-555-0100 or check account_id. It costs $5.50.",
            "Call 1-800-555-0100 or check account_id. It costs $5.50.",
        ),
        ("1️⃣ 🎉", ""),
    ],
)
def test_remove_visual_formatting_from_speech(source, spoken):
    assert speech_text(source).strip() == spoken


def test_model_chunks_preserve_words_and_hide_split_markup():
    formatter = StreamingSpeechText()
    first = formatter.push("I can help with ")
    assert first == ""
    pieces = ["**set", "up** and the [setup ", "guide](", "https://example.com", ") [", "1] 😊."]
    spoken = first + "".join(formatter.push(piece) for piece in pieces) + formatter.finish()
    assert " ".join(spoken.split()) == "I can help with setup and the setup guide ."


def test_streaming_sends_complete_sentences_before_reply_finishes():
    formatter = StreamingSpeechText()
    assert formatter.push("It costs $5.") == ""
    assert formatter.push("50 to re") == ""
    assert formatter.push("place. Next") == "It costs $5.50 to replace. "
    assert formatter.push(" steps are easy। ") == "Next steps are easy। "
    assert formatter.finish() == ""


def test_long_speech_phrase_breaks_at_a_word_boundary():
    formatter = StreamingSpeechText()
    text = "a longer reply " * 25
    phrase = formatter.push(text)
    assert 200 <= len(phrase) <= 221
    assert phrase.endswith(" ")
    assert phrase + formatter.finish() == text


# --- Track D: boundary safety -------------------------------------------


def _stream(pieces):
    formatter = StreamingSpeechText()
    released = []
    for piece in pieces:
        out = formatter.push(piece)
        if out:
            released.append(out)
    tail = formatter.finish()
    if tail:
        released.append(tail)
    return released


@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda c: c.name)
def test_boundary_case_never_splits_inside_a_fragment(case):
    released = _stream(list(case.source))
    spoken = " ".join("".join(released).split())
    assert spoken == " ".join(speech_text(case.source).split())
    for fragment in case.must_not_split_after:
        for chunk in released:
            assert not chunk.rstrip().endswith(fragment), (case.name, fragment, chunk)


def test_dr_title_stays_attached_to_the_name():
    released = _stream(list("Your appointment is with Dr. Patel at 9 a.m. on Tuesday."))
    assert released, "the reply should be released"
    assert not any(chunk.rstrip().endswith("Dr.") for chunk in released)
    joined = "".join(released)
    assert "Dr. Patel" in joined
    assert "9 a.m. on Tuesday" in joined
    # A short reply that contains no early sentence boundary is spoken once.
    assert len(released) == 1


@pytest.mark.parametrize("source, chunks", CHUNKINGS)
def test_chunk_boundaries_do_not_change_spoken_content(source, chunks):
    released = _stream(expand_chunks(source, chunks))
    spoken = " ".join("".join(released).split())
    assert spoken == " ".join(speech_text(source).split())


def test_sentence_boundary_preferred_over_clause():
    formatter = StreamingSpeechText()
    assert formatter.push("Hello there, ") == ""
    assert formatter.push("how are you? ") == "Hello there, how are you? "
    assert formatter.finish() == ""


@pytest.mark.parametrize(
    "source",
    [
        "It costs $5.50. Then tax applies.",
        "The date is 12/06/2026. It is soon.",
        "The time is 9:30. We start now.",
        "Call 1-800-555-0100. We can help.",
        "The version is 1.2.3. It works.",
        "Meet Dr. Patel. He is kind.",
    ],
)
def test_numbers_dates_and_titles_still_end_sentences(source):
    released = [chunk for chunk in _stream(list(source)) if chunk.strip()]
    assert len(released) == 2, released
    assert " ".join("".join(released).split()) == " ".join(speech_text(source).split())


# --- Track D: deadline / release_due ------------------------------------


def test_deadline_is_none_when_idle_and_set_when_holding():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock)
    assert formatter.deadline is None
    formatter.push("one two three")  # holds the final token
    assert formatter.deadline == clock.now + 0.20
    formatter.finish()
    assert formatter.deadline is None


def test_release_due_returns_empty_before_the_budget():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock, first_phrase_budget=0.25)
    formatter.push("A long sentence that has no boundary yet")
    assert formatter.release_due(clock.now) == ""
    assert formatter.release_due(clock.now + 0.24) == ""


def test_release_due_releases_useful_text_when_the_model_stalls():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock, first_phrase_budget=0.20)
    formatter.push("The appointment is with Dr. Patel at the clinic")
    deadline = formatter.deadline
    assert deadline == clock.now + 0.20
    released = formatter.release_due(deadline)
    assert released.strip()
    # The stalled phrase must not end on a title or a dangling word.
    assert not released.rstrip().endswith("Dr.")
    assert released.rstrip().split()[-1].lower() not in {"the", "a", "an", "with", "at"}
    # And nothing was lost.
    full = released + formatter.finish()
    assert " ".join(full.split()) == "The appointment is with Dr. Patel at the clinic"


def test_release_due_bounds_the_chunk_and_arms_the_next_deadline():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock, pause_budget=0.30)
    formatter.push("word " * 200)  # a lot of text with no sentence end
    released = formatter.release_due(clock.now + 1.0)
    assert released.strip()
    assert len(released) <= 221
    assert formatter.deadline == clock.now + 1.0 + 0.30
    # Polling before the deadline holds without advancing (the caller sleeps).
    before = formatter.deadline
    assert formatter.release_due(clock.now + 1.29) == ""
    assert formatter.deadline == before


def test_release_due_advances_when_nothing_is_releasable():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock, pause_budget=0.30)
    formatter.push("x" * 40)  # one unbroken token, held in pending
    first_deadline = formatter.deadline
    assert first_deadline is not None
    assert formatter.release_due(first_deadline) == ""
    second = formatter.deadline
    assert second is not None and second > first_deadline
    assert formatter.release_due(second) == ""
    assert formatter.deadline is not None and formatter.deadline > second


def test_release_due_clears_deadline_once_drained():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock, first_phrase_budget=0.10)
    formatter.push("Short clause, rest")
    released = formatter.release_due(clock.now + 0.10)
    assert released.endswith("Short clause, ")
    assert formatter.deadline is None or formatter.deadline > clock.now
    # finish() always clears.
    formatter.finish()
    assert formatter.deadline is None


def test_finish_clears_deadline_and_flushes_pending_text():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock)
    formatter.push("Dr. Patel")
    assert formatter.deadline is not None
    assert "Dr. Patel" in formatter.finish()
    assert formatter.deadline is None


def test_reset_discards_pending_text_for_cancellation():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock)
    formatter.push("This reply is about to be cancelled")
    assert formatter.deadline is not None
    formatter.reset()
    assert formatter.deadline is None
    assert formatter.finish() == ""


# --- Track D: whole-sentence vs streamed with a simulated model ---------


SLOW_SCHEDULE = [
    (0.0, "The appointment is with Dr. Patel at the clinic"),
    (2.0, " on Tuesday. It will take 30 minutes."),
]


def test_stalled_model_releases_first_phrase_well_before_completion():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock)
    result = simulate_stream(formatter, clock, SLOW_SCHEDULE)
    assert result.first_phrase_seconds is not None
    assert result.first_phrase_seconds < 0.6, result.first_phrase_ms
    assert "Patel" in result.spoken
    assert result.spoken == (
        "The appointment is with Dr. Patel at the clinic on Tuesday. It will take 30 minutes."
    )


def test_model_that_goes_quiet_still_releases_a_safe_phrase():
    clock = FakeClock()
    formatter = StreamingSpeechText(clock=clock)
    result = simulate_stream(
        formatter,
        clock,
        [(0.0, "Your reply is being prepared right now")],
        trailing_stall=1.0,
    )
    # Released from the first-phrase budget long before the 1 s stall ended.
    assert result.first_phrase_seconds is not None
    assert result.first_phrase_seconds <= 0.25
    assert result.spoken == "Your reply is being prepared right now"


def test_whole_sentence_and_streamed_input_are_equivalent():
    text = "The appointment is with Dr. Patel at the clinic on Tuesday. It will take 30 minutes."
    whole_clock = FakeClock()
    whole = simulate_stream(StreamingSpeechText(clock=whole_clock), whole_clock, [(0.0, text)])
    stream_clock = FakeClock()
    streamed = simulate_stream(StreamingSpeechText(clock=stream_clock), stream_clock, SLOW_SCHEDULE)
    assert whole.spoken == streamed.spoken
    # A single-delta reply is spoken in whole sentences; a slow model is released
    # in more, smaller pieces, and still gets something out well before it ends.
    assert streamed.requests > whole.requests
    assert streamed.first_phrase_seconds < 0.6
    assert whole.first_phrase_seconds == 0.0


def test_first_and_subsequent_budgets_do_not_slide_with_deltas():
    clock = FakeClock(start=0.0)
    formatter = StreamingSpeechText(clock=clock)
    assert formatter.push("Try ") == ""
    clock.now = 0.10
    assert formatter.push("this ") == ""
    clock.now = 0.15
    assert formatter.push("answer ") == ""
    assert formatter.deadline == pytest.approx(0.20)
    assert formatter.release_due(0.20) == "Try this answer "
    assert formatter.deadline is None
    clock.now = 0.25
    assert formatter.push("another ") == ""
    clock.now = 0.40
    assert formatter.push("complete ") == ""
    clock.now = 0.50
    assert formatter.push("phrase ") == ""
    assert formatter.deadline == pytest.approx(0.60)
    assert formatter.release_due(0.60) == "another complete phrase "
    assert not formatter.finish()


def test_expired_budget_waits_for_meaningful_words_not_a_new_budget():
    clock = FakeClock(start=0.0)
    formatter = StreamingSpeechText(clock=clock)
    assert not formatter.push("how ")
    clock.now = 0.20
    assert not formatter.release_due()
    assert formatter.deadline > clock.now  # not a polling loop when no cut is safe
    clock.now = 0.21
    next_poll = formatter.deadline
    assert not formatter.push("to ")
    assert formatter.deadline == next_poll
    clock.now = 0.22
    assert formatter.push("begin ") == "how to begin "
    assert formatter.finish() == ""


def test_deadline_preserves_split_fragments_and_prefers_complete_sentence():
    clock = FakeClock(start=0.0)
    formatter = StreamingSpeechText(clock=clock)
    parts = [formatter.push("Please check with Dr.")]
    clock.now = 0.20
    parts.append(formatter.push(" Patel about $5."))
    clock.now = 0.30
    parts.append(formatter.push("50 and [this "))
    clock.now = 0.65
    parts.append(formatter.push("guide](https://example.com/a.b) now. Next "))
    parts.append(formatter.finish())
    assert "".join(parts) == "Please check with Dr. Patel about $5.50 and this guide now. Next "
    assert not any(part.rstrip().endswith(("Dr.", "$5.", "this")) for part in parts)
    assert any(part.rstrip().endswith("now.") for part in parts)


def test_cancelled_overdue_fragment_never_speaks_in_next_turn():
    clock = FakeClock(start=0.0)
    formatter = StreamingSpeechText(clock=clock)
    formatter.push("Dr.")
    clock.now = 0.21
    assert not formatter.release_due()
    formatter.reset()
    assert formatter.deadline is None
    assert not formatter.release_due(10_000)
    assert formatter.push("A fresh reply ") == ""
    assert formatter.deadline == pytest.approx(0.41)
    assert formatter.finish() == "A fresh reply "


def test_timer_does_not_split_a_grouped_number_or_arm_on_an_omitted_url():
    clock = FakeClock(start=0.0)
    formatter = StreamingSpeechText(clock=clock)
    assert not formatter.push("https://example.org/schedule")
    assert formatter.deadline is None
    assert not formatter.push(" ")
    assert formatter.deadline is None
    clock.now = 0.1
    assert not formatter.push("Please call this number (555) ")
    clock.now = 0.31
    assert formatter.release_due().strip() == "Please call this number"
    assert formatter.finish().strip() == "(555)"


@pytest.mark.parametrize("racing_delta", ["", " ", " extra"])
def test_short_safe_phrase_is_not_starved_by_a_delta_at_the_deadline(racing_delta):
    clock = FakeClock(start=0.0)
    formatter = StreamingSpeechText(clock=clock)
    assert not formatter.push("Call tomorrow ")
    clock.now = 0.20
    assert formatter.push(racing_delta).strip() == "Call tomorrow"
    assert not formatter.release_due()
    assert formatter.finish().strip() == racing_delta.strip()
