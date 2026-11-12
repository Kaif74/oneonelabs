"""Database fencing and finalization for live voice assignments."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import update
from sqlmodel import select

from app.auth import as_utc
from app.core.db import TenantSession
from app.models import RuntimeSession, utcnow
from app.runtime import end_session, resolve_agent, resolve_runtime, session_payload
from app.voice_registry import verify_voice_session


class VoiceOwnershipLost(RuntimeError):
    pass


def lock_assignment(session, runtime, worker_id, generation):
    # Avoid flushing pending transcript/workflow writes before validating the fence.
    with session.no_autoflush:
        row = session.exec(
            select(
                RuntimeSession.voice_worker_id,
                RuntimeSession.voice_generation,
                RuntimeSession.status,
            )
            .where(RuntimeSession.id == runtime.id)
            .with_for_update()
        ).first()
    if row is None or row[0] != worker_id or row[1] != generation or row[2] != "active":
        raise VoiceOwnershipLost("Voice assignment was replaced or ended")


def bind_assignment(engine, session_id, workspace_id, admission):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = session.exec(
            select(RuntimeSession).where(RuntimeSession.id == session_id).with_for_update()
        ).first()
        if runtime is None or runtime.status != "active":
            raise VoiceOwnershipLost("Voice session is unavailable")
        if admission.generation <= runtime.voice_generation:
            raise VoiceOwnershipLost("Voice generation is stale")
        if not verify_voice_session(session_id, admission.worker_id, admission.generation):
            raise VoiceOwnershipLost("Voice assignment expired")
        runtime.voice_worker_id = admission.worker_id
        runtime.voice_generation = admission.generation
        runtime.voice_lease_until = datetime.fromtimestamp(admission.lease_until, UTC)
        session.add(runtime)
        session.commit()


def generation_floor(engine, session_id, workspace_id):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        return resolve_runtime(session, session_id).voice_generation


def renew_deadline(engine, session_id, workspace_id, worker_id, generation, seconds):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        result = session.execute(
            update(RuntimeSession)
            .where(
                RuntimeSession.id == session_id,
                RuntimeSession.voice_worker_id == worker_id,
                RuntimeSession.voice_generation == generation,
                RuntimeSession.status == "active",
            )
            .values(voice_lease_until=utcnow() + timedelta(seconds=seconds))
        )
        session.commit()
        return result.rowcount == 1


def finish_assignment(
    engine, session_id, workspace_id, worker_id, generation, outcome, *, expired_before=None
):
    with TenantSession(engine, workspace_id=workspace_id) as session:
        runtime = session.exec(
            select(RuntimeSession).where(RuntimeSession.id == session_id).with_for_update()
        ).first()
        if (
            runtime is None
            or runtime.voice_worker_id != worker_id
            or runtime.voice_generation != generation
        ):
            return None
        if expired_before is not None:
            if (
                runtime.voice_lease_until is None
                or as_utc(runtime.voice_lease_until) > expired_before
            ):
                return None
            if verify_voice_session(session_id, worker_id, generation):
                return None
        runtime.voice_lease_until = None
        session.add(runtime)
        if runtime.status == "active":
            end_session(session, runtime, outcome=outcome)
        else:
            session.commit()
        return session_payload(
            session, runtime, resolve_agent(session, runtime.agent_id)
        ).model_dump(mode="json")
