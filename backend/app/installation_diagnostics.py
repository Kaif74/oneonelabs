"""Persist operator-started inbound call diagnostics and verified media results."""

from __future__ import annotations

from datetime import timedelta
from secrets import randbelow
from uuid import uuid4

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.licensing.installation import as_utc
from app.models import Call, CarrierEvent, InstallationDiagnosticAttempt, RuntimeSession, utcnow


def start_attempt(
    session: Session, *, workspace_id: str, number_id: str, agent_id: str, release_id: str
) -> InstallationDiagnosticAttempt:
    now = utcnow()
    attempt = session.get(InstallationDiagnosticAttempt, workspace_id, with_for_update=True)
    if attempt is None:
        attempt = InstallationDiagnosticAttempt(workspace_id=workspace_id)
    attempt.id = uuid4().hex
    attempt.number_id = number_id
    attempt.agent_id = agent_id
    attempt.release_id = release_id
    attempt.challenge = f"{randbelow(100_000_000):08d}"
    attempt.started_at = now
    attempt.expires_at = now + timedelta(minutes=10)
    attempt.call_id = None
    attempt.result = ""
    session.add(attempt)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise
    return attempt


def record_result(
    session: Session,
    *,
    call: Call,
    runtime: RuntimeSession,
    digits: str,
    audio_exchanged: bool,
    outcome: str,
) -> None:
    """Called only by authenticated Twilio media finalization."""

    if (
        not digits
        or call.direction != "inbound"
        or runtime.preview
        or runtime.id != call.runtime_session_id
        or runtime.agent_id != call.agent_id
    ):
        return
    attempt = session.get(InstallationDiagnosticAttempt, call.workspace_id)
    now = utcnow()
    if (
        attempt is None
        or attempt.call_id is not None
        or attempt.number_id != call.phone_number_id
        or attempt.agent_id != call.agent_id
        or attempt.release_id != runtime.release_id
        or f"#{attempt.challenge}#" not in digits
        or call.started_at is None
        or not (
            as_utc(attempt.started_at)
            <= as_utc(call.started_at)
            <= now
            <= as_utc(attempt.expires_at)
        )
    ):
        return
    inbound = session.exec(
        select(CarrierEvent.id).where(
            CarrierEvent.call_id == call.id,
            CarrierEvent.provider == "Twilio",
            CarrierEvent.event_type == "inbound",
            CarrierEvent.call_sid == call.provider_call_id,
            CarrierEvent.account_sid == call.carrier_account_sid,
        )
    ).first()
    if inbound is None:
        return
    passed = (
        audio_exchanged
        and runtime.turn_count > 0
        and call.status == "completed"
        and outcome in {"Completed", "Caller disconnected"}
    )
    session.execute(
        update(InstallationDiagnosticAttempt)
        .where(
            InstallationDiagnosticAttempt.workspace_id == call.workspace_id,
            InstallationDiagnosticAttempt.id == attempt.id,
            InstallationDiagnosticAttempt.call_id.is_(None),
        )
        .values(call_id=call.id, result="passed" if passed else "media_incomplete")
    )
