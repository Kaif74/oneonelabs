"""Celery application for durable knowledge ingestion.

Redis is the broker; PostgreSQL is the source of truth for accepted work. A
worker may receive the same message more than once. The job row, not the
message, decides whether work is still claimable.
"""

from __future__ import annotations

import logging

from celery import Celery
from celery.signals import worker_process_init

from app.core.config import get_settings

logger = logging.getLogger("oneone.celery")
settings = get_settings()

celery_app = Celery(
    "oneone",
    broker=settings.redis_url or "memory://",
    include=[
        "app.knowledge_tasks",
        "app.campaign_tasks",
        "app.recording_tasks",
        "app.webhook_tasks",
    ],
)

celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    result_backend=None,
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_soft_time_limit=settings.knowledge_job_lease_seconds - 5,
    task_time_limit=settings.knowledge_job_lease_seconds - 1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={
        "socket_connect_timeout": 3,
        "socket_timeout": 3,
        "visibility_timeout": 3600,
    },
    task_routes={
        "oneone.knowledge.process_job": {"queue": "knowledge"},
        "oneone.knowledge.process_index_job": {"queue": "knowledge"},
        "oneone.campaign.process_job": {"queue": "campaign"},
        "oneone.recordings.process_job": {"queue": "recordings"},
        "oneone.webhook.process_delivery": {"queue": "webhooks"},
    },
    task_default_queue="knowledge",
)


@worker_process_init.connect
def warm_embedding_model_on_worker(**_kwargs) -> None:
    """Load the local model before the first task so cold start is observable."""

    from app.embeddings import warm_embedding_model

    try:
        warmed = warm_embedding_model()
    except Exception:  # noqa: BLE001 - fail the worker process, not a claimed job
        logger.exception("Local embedding model warmup failed; refusing to start worker")
        raise
    if warmed:
        logger.info("Local embedding model loaded in worker process")
