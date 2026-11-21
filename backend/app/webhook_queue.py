"""Publish durable webhook delivery job references to Celery.

Only the job and workspace identifiers cross the broker. Event bodies, endpoint
secrets and delivery errors stay in PostgreSQL. Publishing is best effort after
the producer's database commit; recovery republishes committed rows whose
wake-up was lost.
"""

from __future__ import annotations

import logging

from app.core.config import get_settings

logger = logging.getLogger("oneone.webhooks.queue")

TASK_NAME = "oneone.webhook.process_delivery"
QUEUE_NAME = "webhooks"


def publish_job(job_id: str, workspace_id: str) -> bool:
    settings = get_settings()
    if not settings.redis_url:
        logger.warning(
            "Webhook delivery not published because ONEONE_REDIS_URL is unset job=%s",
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
        return True
    except Exception:  # noqa: BLE001 - recovery republishes queued rows
        logger.exception("Webhook delivery publish failed job=%s", job_id)
        return False
