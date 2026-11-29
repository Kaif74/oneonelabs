import pytest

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
    assert first == "I can help with "
    pieces = ["**set", "up** and the [setup ", "guide](", "https://example.com", ") [", "1] 😊."]
    spoken = first + "".join(formatter.push(piece) for piece in pieces) + formatter.finish()
    assert " ".join(spoken.split()) == "I can help with setup and the setup guide ."
