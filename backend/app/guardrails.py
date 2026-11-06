"""Guardrail evaluation for the agent runtime.

Guardrails are configured per agent and applied to both the caller's message
and the model's reply. A ``block`` rule stops the turn, ``redact`` masks the
matched content, and ``warn`` records the match without changing the text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from app.models import Guardrail

DEFAULT_BLOCK_MESSAGE = (
    "I'm not able to help with that. Let me connect you with a teammate."
)
DEFAULT_REDACTION = "[redacted]"

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    (
        "phone",
        re.compile(r"(?<!\d)(?:\+?\d[\d\s().-]{6,}\d)(?!\d)"),
    ),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    (
        "card",
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
    ),
)

Direction = Literal["input", "output"]


@dataclass
class GuardrailEvent:
    guardrail_id: str
    name: str
    kind: str
    action: str
    direction: Direction
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "guardrail_id": self.guardrail_id,
            "name": self.name,
            "kind": self.kind,
            "action": self.action,
            "direction": self.direction,
            "detail": self.detail,
        }


@dataclass
class GuardrailOutcome:
    text: str
    blocked: bool = False
    events: list[GuardrailEvent] = field(default_factory=list)


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _terms(config: dict[str, Any]) -> list[str]:
    terms: list[str] = []
    for key in ("phrases", "terms", "words", "topics"):
        terms.extend(_string_list(config.get(key)))
    return list(dict.fromkeys(term.lower() for term in terms))


def _max_characters(config: dict[str, Any]) -> int | None:
    for key in ("max_characters", "max_chars", "max_length"):
        value = config.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


def _custom_patterns(config: dict[str, Any]) -> list[re.Pattern[str]]:
    raw = _string_list(config.get("patterns"))
    if not raw:
        pattern = config.get("pattern") or config.get("regex")
        if isinstance(pattern, str) and pattern.strip():
            raw = [pattern.strip()]
    patterns: list[re.Pattern[str]] = []
    for item in raw:
        try:
            patterns.append(re.compile(item, re.IGNORECASE))
        except re.error:
            continue
    return patterns


def _match_terms(text: str, terms: list[str]) -> list[str]:
    lowered = text.lower()
    return [term for term in terms if term in lowered]


def _redact_terms(text: str, terms: list[str], replacement: str) -> str:
    result = text
    for term in terms:
        result = re.sub(re.escape(term), replacement, result, flags=re.IGNORECASE)
    return result


def _pii_matches(text: str, config: dict[str, Any]) -> list[tuple[str, str]]:
    matches: list[tuple[str, str]] = []
    for label, pattern in _PII_PATTERNS:
        for match in pattern.finditer(text):
            matches.append((label, match.group(0)))
    for pattern in _custom_patterns(config):
        for match in pattern.finditer(text):
            matches.append(("custom", match.group(0)))
    return matches


def _redact_pii(text: str, config: dict[str, Any], replacement: str) -> str:
    result = text
    for _label, pattern in _PII_PATTERNS:
        result = pattern.sub(replacement, result)
    for pattern in _custom_patterns(config):
        result = pattern.sub(replacement, result)
    return result


def _apply_rule(
    rule: Guardrail, text: str, direction: Direction
) -> tuple[str, GuardrailEvent | None]:
    config = rule.config or {}
    action = rule.action
    replacement = str(config.get("replacement") or DEFAULT_REDACTION)
    message = str(config.get("message") or DEFAULT_BLOCK_MESSAGE)

    if rule.kind in {"blocklist", "topic"}:
        terms = _terms(config)
        matches = _match_terms(text, terms)
        if not matches:
            return text, None
        detail = f"Matched {', '.join(matches[:3])}"
        if action == "redact":
            return _redact_terms(text, terms, replacement), GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        if action == "block":
            return message, GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        return text, GuardrailEvent(
            rule.id, rule.name, rule.kind, action, direction, detail
        )

    if rule.kind == "pii":
        matches = _pii_matches(text, config)
        if not matches:
            return text, None
        labels = sorted({label for label, _value in matches})
        detail = f"Detected {', '.join(labels)}"
        if action == "block":
            return message, GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        if action == "redact":
            return _redact_pii(text, config, replacement), GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        return text, GuardrailEvent(
            rule.id, rule.name, rule.kind, action, direction, detail
        )

    if rule.kind == "length":
        if direction == "input":
            return text, None
        limit = _max_characters(config)
        if limit is None or len(text) <= limit:
            return text, None
        detail = f"Reply was {len(text)} characters, limit is {limit}"
        if action == "block":
            return message, GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        if action == "redact":
            trimmed = text[: max(1, limit - 1)].rstrip()
            return f"{trimmed}…", GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        return text, GuardrailEvent(
            rule.id, rule.name, rule.kind, action, direction, detail
        )

    if rule.kind == "custom":
        patterns = _custom_patterns(config)
        match = next(
            (match for pattern in patterns for match in pattern.finditer(text)),
            None,
        )
        if match is None:
            return text, None
        detail = f"Matched custom pattern {match.group(0)[:80]}"
        if action == "block":
            return message, GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        if action == "redact":
            redacted = text
            for pattern in patterns:
                redacted = pattern.sub(replacement, redacted)
            return redacted, GuardrailEvent(
                rule.id, rule.name, rule.kind, action, direction, detail
            )
        return text, GuardrailEvent(
            rule.id, rule.name, rule.kind, action, direction, detail
        )

    return text, None


def evaluate_guardrails(
    rules: list[Guardrail], text: str, *, direction: Direction
) -> GuardrailOutcome:
    """Apply enabled guardrails in order and return the possibly changed text."""
    current = text
    blocked = False
    events: list[GuardrailEvent] = []
    for rule in rules:
        if not rule.enabled:
            continue
        current, event = _apply_rule(rule, current, direction)
        if event is None:
            continue
        events.append(event)
        if event.action == "block":
            blocked = True
            # A blocking rule stops the turn; later rules cannot re-open it.
            break
    return GuardrailOutcome(text=current, blocked=blocked, events=events)
