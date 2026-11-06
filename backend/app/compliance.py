"""Phone normalization and do-not-call enforcement."""

from __future__ import annotations

import re

from sqlmodel import Session, select

from app.models import DoNotCallEntry


class DncViolationError(ValueError):
    """The destination number is on the do-not-call list."""


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return digits


def is_on_dnc(session: Session, phone: str) -> bool:
    target = normalize_phone(phone)
    if not target:
        return False
    entries = session.exec(select(DoNotCallEntry)).all()
    return any(normalize_phone(entry.phone) == target for entry in entries)


def ensure_not_dnc(session: Session, phone: str) -> None:
    if is_on_dnc(session, phone):
        raise DncViolationError(f"{phone} is on the do-not-call list")
