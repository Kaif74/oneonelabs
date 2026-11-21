"""Enforce workspace conversation retention.

Run this from cron, a systemd timer, or a platform scheduler:

    uv run python -m app.retention

It deletes conversations older than each workspace's ``retention_days`` and the
runtime sessions and tool calls attached to them. Calls and issues are kept but
unlinked. It also removes expired campaign dispatch request records and terminal
job/attempt history; ambiguous attempts and their calls are retained for
reconciliation. The command is idempotent and prints a JSON summary of
per-workspace counts.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.core.db import TenantSession, get_engine
from app.models import (
    Call,
    Conversation,
    Issue,
    RuntimeSession,
    ToolCall,
    Workspace,
    utcnow,
)

logger = logging.getLogger("oneone.retention")


def purge_expired_conversations(
    session: TenantSession,
    *,
    retention_days: int,
    now: datetime | None = None,
) -> dict[str, int]:
    """Delete conversations started before the retention cutoff."""
    cutoff = (now or utcnow()) - timedelta(days=retention_days)
    conversations = session.exec(
        select(Conversation).where(Conversation.started_at < cutoff)
    ).all()
    counts = {
        "conversations": len(conversations),
        "runtime_sessions": 0,
        "tool_calls": 0,
        "calls_unlinked": 0,
        "issues_unlinked": 0,
    }
    if not conversations:
        return counts

    conversation_ids = [conversation.id for conversation in conversations]

    runtime_sessions = session.exec(
        select(RuntimeSession).where(
            RuntimeSession.conversation_id.in_(conversation_ids)
        )
    ).all()
    for runtime in runtime_sessions:
        session.delete(runtime)
    counts["runtime_sessions"] = len(runtime_sessions)

    tool_calls = session.exec(
        select(ToolCall).where(ToolCall.conversation_id.in_(conversation_ids))
    ).all()
    for tool_call in tool_calls:
        session.delete(tool_call)
    counts["tool_calls"] = len(tool_calls)

    calls = session.exec(
        select(Call).where(Call.conversation_id.in_(conversation_ids))
    ).all()
    if calls:
        from app.recordings import _queue_calls_deletion

        _queue_calls_deletion(
            session,
            [call.id for call in calls],
            reason="conversation_retention",
            now=now or utcnow(),
        )
    for call in calls:
        call.conversation_id = None
        session.add(call)
    counts["calls_unlinked"] = len(calls)

    issues = session.exec(
        select(Issue).where(Issue.conversation_id.in_(conversation_ids))
    ).all()
    for issue in issues:
        issue.conversation_id = None
        session.add(issue)
    counts["issues_unlinked"] = len(issues)

    for conversation in conversations:
        session.delete(conversation)

    session.commit()
    return counts


def run_retention(
    engine: Engine | None = None, *, now: datetime | None = None
) -> dict[str, Any]:
    """Apply every workspace's retention policy. Safe to run repeatedly."""
    active_engine = engine or get_engine()
    with Session(active_engine) as meta:
        policies = [
            (workspace.id, workspace.retention_days)
            for workspace in meta.exec(select(Workspace)).all()
        ]

    results: dict[str, Any] = {}
    for workspace_id, retention_days in policies:
        if retention_days < 1:
            logger.warning(
                "retention skipped workspace=%s retention_days=%s",
                workspace_id,
                retention_days,
            )
            results[workspace_id] = {"skipped": 1}
            continue
        with TenantSession(active_engine, workspace_id=workspace_id) as session:
            counts = purge_expired_conversations(
                session, retention_days=retention_days, now=now
            )
            from app.campaign_dispatch import cleanup_dispatch_records

            counts["dispatch"] = cleanup_dispatch_records(session, now=now)
        if counts["conversations"] or any(counts["dispatch"].values()):
            logger.info(
                "retention workspace=%s deleted=%s",
                workspace_id,
                counts,
            )
        results[workspace_id] = counts
    # Private recording retention is a separate, media-aware sweep. It queues
    # idempotent deletion of expired media and purges old tombstones while
    # retaining consent evidence.
    from app.recordings import expire_recordings

    results["_recordings"] = expire_recordings(active_engine, now=now)
    return results


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    print(json.dumps(run_retention(), sort_keys=True))


if __name__ == "__main__":
    main()
