"""Publish durable recording job references to Celery.

Only the job and workspace identifiers cross the broker. Storage keys, carrier
credentials, media URLs, and errors stay in the database. Publishing is best
effort after the database commit; recovery republishes queued rows when this
fails.
"""

from __future__ import annotations

import logging

from app.core.config import get_settings

logger = logging.getLogger("oneone.recordings.queue")

TASK_NAME = "oneone.recordings.process_job"


def publish_job(job_id: str, workspace_id: str) -> bool:
    settings = get_settings()
    if not settings.redis_url:
        logger.warning(
            "Recording job not published because ONEONE_REDIS_URL is unset job=%s",
            job_id,
        )
        return False
    try:
        from app.celery_app import celery_app

        celery_app.send_task(
            TASK_NAME,
            args=[job_id, workspace_id],
            queue="recordings",
        )
        return True
    except Exception:  # noqa: BLE001 - recovery republishes queued rows
        logger.exception("Recording job publish failed job=%s", job_id)
        return False
