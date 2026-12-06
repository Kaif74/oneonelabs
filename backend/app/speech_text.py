"""Convert model text to speech input without changing the transcript."""

import re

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
_LAST_TOKEN = re.compile(r"\S+\Z")
_MAX_PENDING = 512
_SENTENCE_BOUNDARY = re.compile(r"""(?<!\b[A-Za-z])[.!?。！？।]+["'”’)]*(?=\s)""")
_MAX_PHRASE = 220


def speech_text(text: str) -> str:
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _CITATION.sub("", text)
    text = _BARE_URL.sub("", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"\\([\\*`_#>\[\]~-])", r"\1", text)
    text = _LIST_MARKER.sub("", text)
    text = re.sub(r"[*`]+|~~+|(?<!\w)_+|_+(?!\w)", "", text)
    return re.sub(r"\s+", " ", text)


class StreamingSpeechText:
    """Collect clean speech phrases across model deltas."""

    def __init__(self) -> None:
        self._pending = ""
        self._phrase = ""

    def _take_clean_text(self, text: str) -> str:
        self._pending += text
        end = len(self._pending)
        for pattern in (_LAST_TOKEN, _INCOMPLETE_LINK):
            match = pattern.search(self._pending)
            if match and end - match.start() <= _MAX_PENDING:
                end = min(end, match.start())
        ready, self._pending = self._pending[:end], self._pending[end:]
        return speech_text(ready)

    def push(self, text: str) -> str:
        """Collect spoken text until a sentence or a long phrase is ready."""
        self._phrase += self._take_clean_text(text)
        boundary = max(
            (match.end() for match in _SENTENCE_BOUNDARY.finditer(self._phrase)),
            default=0,
        )
        if not boundary and len(self._phrase) >= _MAX_PHRASE:
            boundary = self._phrase.rfind(" ", 0, _MAX_PHRASE + 1) + 1
            if not boundary:
                boundary = self._phrase.find(" ") + 1
        if not boundary:
            return ""
        # Carry the separator with the outgoing text in case the provider joins
        # this Speak message to the next one in its internal text buffer.
        if self._phrase[boundary : boundary + 1] == " ":
            boundary += 1
        ready, self._phrase = self._phrase[:boundary], self._phrase[boundary:]
        return ready

    def finish(self) -> str:
        ready = self._phrase + speech_text(self._pending)
        self._phrase = self._pending = ""
        return ready
