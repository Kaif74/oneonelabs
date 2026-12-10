"""Finalize abandoned voice sessions after their persisted lease expires."""

import argparse
import logging
import time

from sqlmodel import Session, select

from app.core.config import get_settings
from app.core.db import get_engine
from app.models import RuntimeSession, utcnow
from app.telemetry import log_event, session_ref
from app.voice_ownership import finish_assignment
from app.voice_registry import VoiceRegistryUnavailable, release_voice_session

logger = logging.getLogger("oneone.voice_recovery")


def recover_voice_sessions(engine=None, *, now=None):
    engine = engine or get_engine()
    current = now or utcnow()
    with Session(engine) as session:
        rows = session.exec(
            select(
                RuntimeSession.id,
                RuntimeSession.workspace_id,
                RuntimeSession.voice_worker_id,
                RuntimeSession.voice_generation,
            )
            .where(
                RuntimeSession.status == "active",
                RuntimeSession.voice_worker_id.is_not(None),
                RuntimeSession.voice_lease_until <= current,
            )
            .limit(200)
        ).all()
    recovered = 0
    for session_id, workspace_id, worker_id, generation in rows:
        try:
            payload = finish_assignment(
                engine,
                session_id,
                workspace_id,
                worker_id,
                generation,
                "Voice worker ownership expired",
                expired_before=current,
            )
            if payload is not None:
                release_voice_session(session_id, worker_id, generation)
                recovered += 1
        except VoiceRegistryUnavailable:
            break  # Ownership cannot be established during a Redis outage.
        except Exception:  # noqa: BLE001 - one bad row must not abort the batch
            log_event(
                "voice.recovery.failed",
                severity="ERROR",
                reason="unexpected",
                session_ref=session_ref(session_id),
            )
    return recovered


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            logger.info("Recovered voice sessions count=%s", recover_voice_sessions())
        except Exception as exc:
            logger.error("Voice recovery unavailable error=%s", type(exc).__name__)
            if not args.loop:
                raise SystemExit(1) from None
        if not args.loop:
            return
        time.sleep(get_settings().voice_reaper_interval_seconds)


if __name__ == "__main__":
    main()
