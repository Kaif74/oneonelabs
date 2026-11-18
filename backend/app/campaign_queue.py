"""Publish durable campaign job references to Celery.

Only the job id and workspace id cross the broker. Contact numbers, consent
evidence, carrier errors and attempt history stay in PostgreSQL. Publishing is a
best-effort wake-up after the database commit; the recovery process re-publishes
queued rows when the broker or a worker is unavailable.
"""

from __future__ import annotations

import logging

from app.core.config import get_settings

logger = logging.getLogger("oneone.campaign.queue")

TASK_NAME = "oneone.campaign.process_job"
QUEUE_NAME = "campaign"


def publish_job(job_id: str, workspace_id: str) -> bool:
    settings = get_settings()
    if not settings.redis_url:
        logger.warning(
            "Campaign job not published because ONEONE_REDIS_URL is unset job=%s",
            job_id,
        )
        return False
    try:
        from app.celery_app import celery_app

        celery_app.send_task(
            TASK_NAME,
            args=[job_id, workspace_id],
            queue=QUEUE_NAME,
        )
    except Exception as exc:  # noqa: BLE001 - broker failure must not reject work
        logger.warning(
            "Campaign job publish failed job=%s error=%s",
            job_id,
            type(exc).__name__,
        )
        return False
    return True
