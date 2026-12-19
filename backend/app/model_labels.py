"""Bounded model labels for authenticated preview diagnostics."""

import re

_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+@:/ -]{0,99}")
_CREDENTIAL = re.compile(r"(?i)^(?:(?:sk-|gsk_|gh[pousr]_|eyJ)\S{12,}|bearer )")


def preview_model_label(value: str | None, *, api_key: str = "") -> str | None:
    if not value:
        return None
    label = value.strip()
    if (
        not _MODEL.fullmatch(label) or "://" in label or _CREDENTIAL.match(label)
        or (api_key and api_key in label)
    ):
        return None
    return label
