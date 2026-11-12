"""Publish durable knowledge job references to Celery.

Only job and workspace identifiers cross the broker. Source text, URLs, paths
and errors stay in the database. Publishing is best effort after the database
commit; the recovery process re-publishes queued rows when this fails.
"""

from __future__ import annotations

import logging

from app.core.config import get_settings

logger = logging.getLogger("oneone.knowledge.queue")

TASK_NAME = "oneone.knowledge.process_job"
INDEX_TASK_NAME = "oneone.knowledge.process_index_job"


def _publish(task_name: str, job_id: str, workspace_id: str) -> bool:
    settings = get_settings()
    if not settings.redis_url:
        logger.warning(
            "Knowledge job not published because ONEONE_REDIS_URL is unset job=%s",
            job_id,
        )
        return False
    try:
        from app.celery_app import celery_app

        celery_app.send_task(
            task_name,
            args=[job_id, workspace_id],
            queue="knowledge",
        )
    except Exception as exc:  # noqa: BLE001 - broker failure must not reject work
        logger.warning(
            "Knowledge job publish failed job=%s error=%s",
            job_id,
            type(exc).__name__,
        )
        return False
    return True


def publish_job(job_id: str, workspace_id: str) -> bool:
    return _publish(TASK_NAME, job_id, workspace_id)


def publish_index_job(job_id: str, workspace_id: str) -> bool:
    return _publish(INDEX_TASK_NAME, job_id, workspace_id)
