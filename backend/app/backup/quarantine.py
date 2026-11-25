"""Post-restore quarantine for captured in-flight work.

A backup cannot capture Redis leases, carrier sockets or provider streaming
state.  Restoring database rows that still say ``active`` would let runtime or
knowledge recovery machinery pick up work that was already partly executed.
This module marks those rows as interrupted inside one transaction so no
captured in-flight turn, indexing job or outbound dial can be replayed
automatically.  Operators can review and explicitly retry the work afterwards.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import bindparam, create_engine, inspect, text
from sqlalchemy.engine import Engine

from app.backup.database import normalize_database_url
from app.backup.errors import DatabaseToolError

_RESTORE_ERROR = "Interrupted by backup restore; review and retry manually"
_RESTORE_OUTCOME = "Interrupted by restore"


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def _columns(engine: Engine, table: str) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns(table)}


def quarantine_restored_database(
    database_url: str, *, now: datetime | None = None
) -> dict[str, int]:
    """Neutralize captured in-flight state; returns affected row counts."""

    engine = create_engine(normalize_database_url(database_url), pool_pre_ping=True)
    timestamp = now or datetime.now(UTC)
    counts = {
        "runtime_sessions": 0,
        "knowledge_jobs": 0,
        "knowledge_index_jobs": 0,
        "knowledge_index_versions": 0,
        "knowledge_indexes": 0,
        "calls": 0,
        "campaign_dispatch_jobs": 0,
        "recording_jobs": 0,
        "campaign_attempts": 0,
        "campaign_contacts": 0,
        "outbound_campaigns": 0,
        "conversations": 0,
        "webhook_delivery_jobs": 0,
        "webhook_delivery_attempts": 0,
        "installation_setup_codes": 0,
    }
    try:
        tables = _tables(engine)
        columns = {table: _columns(engine, table) for table in tables}
        with engine.begin() as connection:
            conversation_ids: list[str] = []
            if "runtime_sessions" in tables and "status" in columns["runtime_sessions"]:
                if "conversation_id" in columns["runtime_sessions"]:
                    conversation_ids = [
                        str(row[0])
                        for row in connection.execute(
                            text(
                                "SELECT conversation_id FROM runtime_sessions "
                                "WHERE status = 'active' AND conversation_id IS NOT NULL"
                            )
                        ).all()
                    ]
                assignments = ["status = 'ended'"]
                if "ended_at" in columns["runtime_sessions"]:
                    assignments.append("ended_at = COALESCE(ended_at, :now)")
                if "updated_at" in columns["runtime_sessions"]:
                    assignments.append("updated_at = :now")
                if "voice_worker_id" in columns["runtime_sessions"]:
                    assignments.append("voice_worker_id = NULL")
                if "voice_lease_until" in columns["runtime_sessions"]:
                    assignments.append("voice_lease_until = NULL")
                where = "status = 'active'"
                result = connection.execute(
                    text(
                        f"UPDATE runtime_sessions SET {', '.join(assignments)} WHERE {where}"
                    ),
                    {"now": timestamp},
                )
                counts["runtime_sessions"] = int(result.rowcount or 0)

            if "knowledge_jobs" in tables and "status" in columns["knowledge_jobs"]:
                assignments = ["status = 'failed'"]
                params: dict[str, object] = {"now": timestamp, "error": _RESTORE_ERROR}
                if "error" in columns["knowledge_jobs"]:
                    assignments.append("error = :error")
                if "finished_at" in columns["knowledge_jobs"]:
                    assignments.append("finished_at = COALESCE(finished_at, :now)")
                if "updated_at" in columns["knowledge_jobs"]:
                    assignments.append("updated_at = :now")
                for clear in ("claim_token", "locked_by", "lease_expires_at", "dispatched_at"):
                    if clear in columns["knowledge_jobs"]:
                        assignments.append(f"{clear} = NULL")
                result = connection.execute(
                    text(
                        "UPDATE knowledge_jobs SET "
                        + ", ".join(assignments)
                        + " WHERE status IN ('queued', 'running')"
                    ),
                    params,
                )
                counts["knowledge_jobs"] = int(result.rowcount or 0)

            # Index-build jobs are a separate durable lifecycle. Failing them
            # clears their lease and stops the recovery loop from ever
            # republishing captured work; a workspace whose build was
            # interrupted is rebuilt only through an explicit operator action.
            if "knowledge_index_jobs" in tables and "status" in columns["knowledge_index_jobs"]:
                assignments = ["status = 'failed'"]
                index_job_params: dict[str, object] = {
                    "now": timestamp,
                    "error": _RESTORE_ERROR,
                }
                if "error" in columns["knowledge_index_jobs"]:
                    assignments.append("error = :error")
                if "finished_at" in columns["knowledge_index_jobs"]:
                    assignments.append("finished_at = COALESCE(finished_at, :now)")
                if "updated_at" in columns["knowledge_index_jobs"]:
                    assignments.append("updated_at = :now")
                for clear in (
                    "claim_token",
                    "locked_by",
                    "lease_expires_at",
                    "dispatched_at",
                ):
                    if clear in columns["knowledge_index_jobs"]:
                        assignments.append(f"{clear} = NULL")
                result = connection.execute(
                    text(
                        "UPDATE knowledge_index_jobs SET "
                        + ", ".join(assignments)
                        + " WHERE status IN ('queued', 'running')"
                    ),
                    index_job_params,
                )
                counts["knowledge_index_jobs"] = int(result.rowcount or 0)

            # Discard half-built immutable versions so no partial version is
            # ever activated, then release the workspace build pointer. Ready
            # versions, the active pointer and release/session references are
            # left untouched.
            if (
                "knowledge_index_versions" in tables
                and "status" in columns["knowledge_index_versions"]
            ):
                building_ids = [
                    str(row[0])
                    for row in connection.execute(
                        text(
                            "SELECT id FROM knowledge_index_versions "
                            "WHERE status = 'building'"
                        )
                    ).all()
                ]
                if building_ids:
                    if "knowledge_index_chunks" in tables and "version_id" in columns[
                        "knowledge_index_chunks"
                    ]:
                        connection.execute(
                            text(
                                "DELETE FROM knowledge_index_chunks "
                                "WHERE version_id IN :version_ids"
                            ).bindparams(bindparam("version_ids", expanding=True)),
                            {"version_ids": building_ids},
                        )
                    if "knowledge_index_documents" in tables and "version_id" in columns[
                        "knowledge_index_documents"
                    ]:
                        connection.execute(
                            text(
                                "DELETE FROM knowledge_index_documents "
                                "WHERE version_id IN :version_ids"
                            ).bindparams(bindparam("version_ids", expanding=True)),
                            {"version_ids": building_ids},
                        )
                    assignments = ["status = 'failed'"]
                    version_params: dict[str, object] = {
                        "now": timestamp,
                        "error": _RESTORE_ERROR,
                    }
                    if "failure_reason" in columns["knowledge_index_versions"]:
                        assignments.append("failure_reason = :error")
                    if "failed_at" in columns["knowledge_index_versions"]:
                        assignments.append("failed_at = COALESCE(failed_at, :now)")
                    if "updated_at" in columns["knowledge_index_versions"]:
                        assignments.append("updated_at = :now")
                    result = connection.execute(
                        text(
                            "UPDATE knowledge_index_versions SET "
                            + ", ".join(assignments)
                            + " WHERE id IN :version_ids"
                        ).bindparams(bindparam("version_ids", expanding=True)),
                        {**version_params, "version_ids": building_ids},
                    )
                    counts["knowledge_index_versions"] = int(result.rowcount or 0)

            if "knowledge_indexes" in tables and "building_job_id" in columns[
                "knowledge_indexes"
            ]:
                assignments = ["building_job_id = NULL"]
                if "updated_at" in columns["knowledge_indexes"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE knowledge_indexes SET "
                        + ", ".join(assignments)
                        + " WHERE building_job_id IS NOT NULL"
                    ),
                    {"now": timestamp},
                )
                counts["knowledge_indexes"] = int(result.rowcount or 0)

            interrupted_call_ids: list[str] = []
            if "calls" in tables and {"status", "ended_at"} <= columns["calls"]:
                if "id" in columns["calls"]:
                    interrupted_call_ids = [
                        str(row[0])
                        for row in connection.execute(
                            text("SELECT id FROM calls WHERE status = 'in_progress'")
                        ).all()
                    ]
                assignments = ["status = 'interrupted'", "ended_at = COALESCE(ended_at, :now)"]
                if "outcome" in columns["calls"]:
                    assignments.append(
                        "outcome = CASE WHEN outcome IS NULL OR outcome = '' "
                        "OR outcome = 'Dialing' THEN :outcome ELSE outcome END"
                    )
                result = connection.execute(
                    text(
                        "UPDATE calls SET "
                        + ", ".join(assignments)
                        + " WHERE status = 'in_progress'"
                    ),
                    {"now": timestamp, "outcome": _RESTORE_OUTCOME},
                )
                counts["calls"] = int(result.rowcount or 0)

            if interrupted_call_ids and "campaign_contacts" in tables and {
                "status",
                "last_call_id",
            } <= columns["campaign_contacts"]:
                result = connection.execute(
                    text(
                        "UPDATE campaign_contacts SET status = 'interrupted' "
                        "WHERE status IN ('dialed', 'in_progress') "
                        "AND last_call_id IN :call_ids"
                    ).bindparams(bindparam("call_ids", expanding=True)),
                    {"call_ids": interrupted_call_ids},
                )
                counts["campaign_contacts"] = int(result.rowcount or 0)
            if "campaign_contacts" in tables and "status" in columns["campaign_contacts"]:
                result = connection.execute(
                    text(
                        "UPDATE campaign_contacts SET status = 'interrupted' "
                        "WHERE status = 'in_progress'"
                    )
                )
                counts["campaign_contacts"] += int(result.rowcount or 0)

            # Campaign dispatch is another durable writer. A restored attempt
            # may have reached the carrier before the backup was captured, so
            # it becomes ambiguous instead of being retried automatically. The
            # matching job is blocked for explicit operator review and resume.
            active_attempt_contact_ids: list[int] = []
            if "campaign_attempts" in tables and "status" in columns["campaign_attempts"]:
                if "contact_id" in columns["campaign_attempts"]:
                    active_attempt_contact_ids = [
                        int(row[0])
                        for row in connection.execute(
                            text(
                                "SELECT DISTINCT contact_id FROM campaign_attempts "
                                "WHERE status IN "
                                "('claimed','dialing','accepted','ambiguous')"
                            )
                        ).all()
                    ]
                assignments = ["status = 'ambiguous'"]
                attempt_params: dict[str, object] = {"now": timestamp}
                if "error" in columns["campaign_attempts"]:
                    assignments.append("error = :error")
                    attempt_params["error"] = _RESTORE_ERROR
                if "updated_at" in columns["campaign_attempts"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE campaign_attempts SET "
                        + ", ".join(assignments)
                        + " WHERE status IN ('claimed','dialing','accepted')"
                    ),
                    attempt_params,
                )
                counts["campaign_attempts"] = int(result.rowcount or 0)

            if active_attempt_contact_ids and "campaign_contacts" in tables and {
                "status",
            } <= columns["campaign_contacts"]:
                assignments = ["status = 'ambiguous'"]
                if "updated_at" in columns["campaign_contacts"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE campaign_contacts SET "
                        + ", ".join(assignments)
                        + " WHERE id IN :contact_ids AND status != 'ambiguous'"
                    ).bindparams(bindparam("contact_ids", expanding=True)),
                    {"contact_ids": active_attempt_contact_ids, "now": timestamp},
                )
                counts["campaign_contacts"] += int(result.rowcount or 0)

            if "campaign_dispatch_jobs" in tables and "status" in columns[
                "campaign_dispatch_jobs"
            ]:
                assignments = ["status = 'blocked'", "pause_reason = 'restore_review'"]
                job_params: dict[str, object] = {"now": timestamp, "error": _RESTORE_ERROR}
                if "last_error" in columns["campaign_dispatch_jobs"]:
                    assignments.append("last_error = :error")
                if "updated_at" in columns["campaign_dispatch_jobs"]:
                    assignments.append("updated_at = :now")
                for clear in (
                    "claim_token",
                    "claimed_by",
                    "lease_expires_at",
                    "dispatched_at",
                ):
                    if clear in columns["campaign_dispatch_jobs"]:
                        assignments.append(f"{clear} = NULL")
                result = connection.execute(
                    text(
                        "UPDATE campaign_dispatch_jobs SET "
                        + ", ".join(assignments)
                        + " WHERE status IN "
                        "('queued','claimed','dialing','accepted','ambiguous')"
                    ),
                    job_params,
                )
                counts["campaign_dispatch_jobs"] = int(result.rowcount or 0)

            if "outbound_campaigns" in tables and "status" in columns["outbound_campaigns"]:
                assignments = ["status = 'paused'"]
                if "pause_reason" in columns["outbound_campaigns"]:
                    assignments.append("pause_reason = 'restore'")
                if "paused_at" in columns["outbound_campaigns"]:
                    assignments.append("paused_at = COALESCE(paused_at, :now)")
                if "updated_at" in columns["outbound_campaigns"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE outbound_campaigns SET "
                        + ", ".join(assignments)
                        + " WHERE status = 'running'"
                    ),
                    {"now": timestamp},
                )
                counts["outbound_campaigns"] = int(result.rowcount or 0)

            if "recording_jobs" in tables and {"status", "kind"} <= columns["recording_jobs"]:
                # Starting capture is not replayable. Retrieval and deletion are
                # idempotent and may resume; a restored deletion must not be lost.
                assignments = ["status = CASE WHEN kind = 'start' THEN 'failed' ELSE 'queued' END"]
                for clear in ("claim_token", "claimed_by", "lease_expires_at"):
                    if clear in columns["recording_jobs"]:
                        assignments.append(f"{clear} = NULL")
                if "attempts" in columns["recording_jobs"]:
                    assignments.append(
                        "attempts = CASE WHEN kind = 'start' THEN attempts ELSE 0 END"
                    )
                if "last_error" in columns["recording_jobs"]:
                    assignments.append("last_error = :error")
                if "available_at" in columns["recording_jobs"]:
                    assignments.append("available_at = :now")
                if "updated_at" in columns["recording_jobs"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE recording_jobs SET "
                        + ", ".join(assignments)
                        + " WHERE status IN ('queued','running')"
                    ),
                    {"now": timestamp, "error": _RESTORE_ERROR},
                )
                counts["recording_jobs"] = int(result.rowcount or 0)

            # Webhook delivery is another durable writer. A restored queued or
            # running delivery must not be delivered automatically, because a
            # receiver may already have accepted an earlier attempt. Park it in
            # ``blocked`` so only an explicit operator review resumes delivery.
            if "webhook_delivery_jobs" in tables and "status" in columns[
                "webhook_delivery_jobs"
            ]:
                assignments = ["status = 'blocked'", "pause_reason = 'restore_review'"]
                job_params: dict[str, object] = {"now": timestamp, "error": _RESTORE_ERROR}
                if "last_error" in columns["webhook_delivery_jobs"]:
                    assignments.append("last_error = :error")
                if "updated_at" in columns["webhook_delivery_jobs"]:
                    assignments.append("updated_at = :now")
                for clear in ("claim_token", "claimed_by", "lease_expires_at", "dispatched_at"):
                    if clear in columns["webhook_delivery_jobs"]:
                        assignments.append(f"{clear} = NULL")
                result = connection.execute(
                    text(
                        "UPDATE webhook_delivery_jobs SET "
                        + ", ".join(assignments)
                        + " WHERE status IN ('queued','running')"
                    ),
                    job_params,
                )
                counts["webhook_delivery_jobs"] = int(result.rowcount or 0)

            if "webhook_delivery_attempts" in tables and "status" in columns[
                "webhook_delivery_attempts"
            ]:
                assignments = ["status = 'abandoned'"]
                attempt_params: dict[str, object] = {"now": timestamp, "error": _RESTORE_ERROR}
                if "error" in columns["webhook_delivery_attempts"]:
                    assignments.append("error = :error")
                if "updated_at" in columns["webhook_delivery_attempts"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE webhook_delivery_attempts SET "
                        + ", ".join(assignments)
                        + " WHERE status = 'running'"
                    ),
                    attempt_params,
                )
                counts["webhook_delivery_attempts"] = int(result.rowcount or 0)

            # A restored one-time setup code must not remain claimable. The
            # administrator binding itself is ordinary database state and is
            # preserved; only outstanding unconsumed codes are discarded.
            if "installation_setup_codes" in tables and "consumed_at" in columns[
                "installation_setup_codes"
            ]:
                result = connection.execute(
                    text(
                        "DELETE FROM installation_setup_codes "
                        "WHERE consumed_at IS NULL"
                    )
                )
                counts["installation_setup_codes"] = int(result.rowcount or 0)

            if conversation_ids and "conversations" in tables and {
                "outcome",
            } <= columns["conversations"]:
                assignments = ["outcome = :outcome"]
                if "updated_at" in columns["conversations"]:
                    assignments.append("updated_at = :now")
                result = connection.execute(
                    text(
                        "UPDATE conversations SET "
                        + ", ".join(assignments)
                        + " WHERE id IN :conversation_ids AND outcome = 'In progress'"
                    ).bindparams(bindparam("conversation_ids", expanding=True)),
                    {
                        "conversation_ids": conversation_ids,
                        "outcome": _RESTORE_OUTCOME,
                        "now": timestamp,
                    },
                )
                counts["conversations"] = int(result.rowcount or 0)
    except Exception as exc:  # noqa: BLE001
        raise DatabaseToolError(f"Post-restore quarantine failed: {exc}") from exc
    finally:
        engine.dispose()
    return counts
