from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from redis import RedisError
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.core.config import Settings, get_settings
from app.diagnostics import bundle as diagnostic_bundle
from app.diagnostics import checks as diagnostic_checks
from app.diagnostics.bundle import BundleError, public_config, write_support_bundle
from app.diagnostics.checks import (
    DiagnosticContext,
    default_checks,
)
from app.diagnostics.models import CheckResult, DiagnosticReport
from app.diagnostics.redaction import SecretRedactor
from app.diagnostics.runner import run_diagnostics
from app.models import (
    CallRecording,
    CampaignAttempt,
    CampaignDispatchJob,
    KnowledgeJob,
    RecordingJob,
    WebhookDeliveryAttempt,
    WebhookDeliveryJob,
)
from app.voice_registry import WORKERS_KEY

MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
FIXED_NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
SEEDED_SECRET = "seeded-secret-value-9f3c2a"
VOICE_SECRET = "seeded-voice-secret-7d1b4e"
LLM_KEY = "sk-seeded-provider-key-1234567890abcdef"
DATABASE_URL = (
    f"postgresql+psycopg://oneone:{SEEDED_SECRET}@db.example.test:5432/oneone"
)


class FakeRedis:
    def __init__(
        self,
        *,
        workers: dict[str, dict[str, object]] | None = None,
        active: dict[str, int] | None = None,
        queue_depth: int = 0,
        fail: bool = False,
        version: str = "7.2.4",
    ) -> None:
        self.workers = workers or {}
        self.active = active or {}
        self.queue_depth = queue_depth
        self.fail = fail
        self.version = version

    def _maybe_fail(self) -> None:
        if self.fail:
            raise RedisError("connection refused")

    def ping(self) -> bool:
        self._maybe_fail()
        return True

    def info(self, section: str | None = None) -> dict[str, str]:
        self._maybe_fail()
        return {"redis_version": self.version}

    def smembers(self, key: str) -> set[str]:
        self._maybe_fail()
        return set(self.workers) if key == WORKERS_KEY else set()

    def hgetall(self, key: str) -> dict[bytes, bytes]:
        self._maybe_fail()
        worker_id = key.rsplit(":", 1)[-1]
        value = self.workers.get(worker_id)
        if value is None:
            return {}
        return {
            str(name).encode(): str(item).encode()
            for name, item in value.items()
        }

    def zcount(self, key: str, minimum: int | str, maximum: int | str) -> int:
        self._maybe_fail()
        worker_id = key.rsplit(":", 2)[-2]
        return int(self.active.get(worker_id, 0))

    def llen(self, key: str) -> int:
        self._maybe_fail()
        return self.queue_depth if key == "knowledge" else 0


def _head_revision() -> str:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head
    return head


@pytest.fixture()
def migrated_engine(tmp_path: Path) -> Engine:
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'diagnostics.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    KnowledgeJob.__table__.create(engine)
    CampaignDispatchJob.__table__.create(engine)
    CampaignAttempt.__table__.create(engine)
    CallRecording.__table__.create(engine)
    RecordingJob.__table__.create(engine)
    WebhookDeliveryJob.__table__.create(engine)
    WebhookDeliveryAttempt.__table__.create(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO alembic_version (version_num) VALUES (?)", (_head_revision(),)
        )
    return engine


def _settings(tmp_path: Path, **overrides) -> Settings:
    storage = tmp_path / "knowledge-storage"
    storage.mkdir(exist_ok=True)
    values = {
        "environment": "development",
        "database_url": f"sqlite:///{(tmp_path / 'diagnostics.db').as_posix()}",
        "secret_key": SEEDED_SECRET,
        "knowledge_storage_dir": str(storage),
        "redis_url": "",
        "voice_worker_enabled": False,
        "provider_allowed_hosts": ["api.openai.com", "api.deepgram.com"],
        # Diagnostics tests exercise a development installation. Licensing is
        # reported as unconfigured rather than failed unless a test opts in to a
        # licensed or production posture.
        "license_dev_mode": True,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _run(settings: Settings, engine: Engine, redis: FakeRedis, **kwargs):
    return run_diagnostics(
        settings=settings,
        engine=engine,
        redis_factory=lambda _url: redis,
        migrations_dir=MIGRATIONS_DIR,
        clock=lambda: FIXED_NOW,
        **kwargs,
    )


def _check(report: DiagnosticReport, identifier: str) -> CheckResult:
    return next(check for check in report.checks if check.id == identifier)


def _flatten_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _flatten_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _flatten_strings(item)


def test_healthy_local_report_has_stable_contract(migrated_engine, tmp_path):
    now_ms = int(time.time() * 1000)
    redis = FakeRedis(
        workers={
            "voice-a": {
                "url": "ws://voice-a:8100/internal/voice",
                "capacity": 2,
                "last_seen": now_ms,
                "draining": "0",
            },
            "voice-b": {
                "url": "ws://voice-b:8100/internal/voice",
                "capacity": 2,
                "last_seen": now_ms - 2000,
                "draining": "0",
            },
        },
        active={"voice-a": 0, "voice-b": 1},
    )
    settings = _settings(
        tmp_path,
        redis_url="redis://redis:6379/0",
        voice_worker_enabled=True,
        voice_worker_secret=VOICE_SECRET,
        llm_api_key=LLM_KEY,
    )
    report = _run(settings, migrated_engine, redis)

    assert report.schema_version == "oneone.diagnostics/1"
    assert report.overall_status == "healthy"
    assert report.exit_code == 0
    assert report.summary == {
        "healthy": 12,
        "failed": 0,
        "unavailable": 0,
        "unconfigured": 2,
        "total": 14,
    }
    assert [check.id for check in report.checks] == [
        "APP-001",
        "CONFIG-001",
        "CONFIG-002",
        "INTEGRATIONS-001",
        "DB-001",
        "SCHEMA-001",
        "REDIS-001",
        "STORAGE-001",
        "LICENSE-001",
        "VOICE-001",
        "KNOWLEDGE-001",
        "CAMPAIGN-001",
        "RECORDING-001",
        "WEBHOOK-001",
    ]
    for check in report.checks:
        assert check.duration_ms >= 0
        assert check.title
        assert check.summary
    voice = _check(report, "VOICE-001")
    assert voice.status == "healthy"
    assert voice.details["ready_workers"] == 2
    assert voice.details["free_capacity"] == 3
    assert voice.details["workers"][0]["heartbeat_age_seconds"] is not None
    knowledge = _check(report, "KNOWLEDGE-001")
    assert knowledge.status == "healthy"
    integrations = _check(report, "INTEGRATIONS-001")
    assert integrations.status == "unconfigured"
    payload = json.dumps(report.to_dict())
    assert SEEDED_SECRET not in payload
    assert VOICE_SECRET not in payload
    assert LLM_KEY not in payload
    assert DATABASE_URL not in payload


def test_storage_check_does_not_create_files(migrated_engine, tmp_path):
    redis = FakeRedis()
    settings = _settings(tmp_path)
    report = _run(settings, migrated_engine, redis)
    assert _check(report, "STORAGE-001").status == "healthy"
    assert list(Path(settings.knowledge_storage_dir).iterdir()) == []


def test_missing_sqlite_database_is_not_created(tmp_path):
    missing = tmp_path / "absent.db"
    settings = _settings(tmp_path, database_url=f"sqlite:///{missing.as_posix()}")
    report = run_diagnostics(
        settings=settings,
        redis_factory=lambda _url: FakeRedis(),
        migrations_dir=MIGRATIONS_DIR,
        clock=lambda: FIXED_NOW,
    )
    assert _check(report, "DB-001").status == "failed"
    assert _check(report, "SCHEMA-001").status == "unavailable"
    assert missing.exists() is False


def test_database_outage_is_bounded_and_other_results_remain(tmp_path):
    settings = _settings(
        tmp_path,
        database_url="postgresql+psycopg://oneone:secret@127.0.0.1:1/oneone",
    )
    started = time.monotonic()
    report = run_diagnostics(
        settings=settings,
        redis_factory=lambda _url: FakeRedis(),
        migrations_dir=MIGRATIONS_DIR,
        timeout=0.5,
        concurrency=4,
        clock=lambda: FIXED_NOW,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 5
    assert _check(report, "DB-001").status in {"failed", "unavailable"}
    assert _check(report, "SCHEMA-001").status in {"failed", "unavailable"}
    assert _check(report, "APP-001").status == "healthy"
    assert _check(report, "CONFIG-001").status == "healthy"
    assert _check(report, "STORAGE-001").status == "healthy"
    assert report.overall_status == "degraded"
    assert report.exit_code == 1


def test_redis_outage_marks_dependents_without_hanging(migrated_engine, tmp_path):
    settings = _settings(
        tmp_path,
        redis_url="redis://redis:6379/0",
        voice_worker_enabled=True,
        voice_worker_secret=VOICE_SECRET,
    )
    report = _run(settings, migrated_engine, FakeRedis(fail=True), timeout=1.0)
    redis_check = _check(report, "REDIS-001")
    voice = _check(report, "VOICE-001")
    knowledge = _check(report, "KNOWLEDGE-001")
    assert redis_check.status == "unavailable"
    assert voice.status == "unavailable"
    assert knowledge.status == "unavailable"
    assert voice.depends_on == ("CONFIG-001", "CONFIG-002", "REDIS-001")
    assert knowledge.depends_on == ("DB-001", "SCHEMA-001", "REDIS-001")
    assert _check(report, "APP-001").status == "healthy"
    assert _check(report, "DB-001").status == "healthy"


def test_schema_mismatch_is_actionable(migrated_engine, tmp_path):
    with migrated_engine.begin() as connection:
        connection.exec_driver_sql("UPDATE alembic_version SET version_num='old-revision'")
    report = _run(_settings(tmp_path), migrated_engine, FakeRedis())
    schema = _check(report, "SCHEMA-001")
    assert schema.status == "failed"
    assert schema.details["current_revision"] == "old-revision"
    assert "does not match" in schema.summary
    assert schema.remediation
    assert report.overall_status == "degraded"


def test_uninitialized_schema_is_failed(migrated_engine, tmp_path):
    with migrated_engine.begin() as connection:
        connection.exec_driver_sql("DELETE FROM alembic_version")
    report = _run(_settings(tmp_path), migrated_engine, FakeRedis())
    schema = _check(report, "SCHEMA-001")
    assert schema.status == "failed"
    assert "not initialized" in schema.summary


def test_storage_missing_is_failed_but_other_checks_run(migrated_engine, tmp_path):
    settings = _settings(tmp_path, knowledge_storage_dir=str(tmp_path / "missing-storage"))
    report = _run(settings, migrated_engine, FakeRedis())
    storage = _check(report, "STORAGE-001")
    assert storage.status == "failed"
    assert storage.details["exists"] is False
    assert "private" not in json.dumps(storage.details)  # path is redacted, no credentials
    assert _check(report, "DB-001").status == "healthy"
    assert _check(report, "SCHEMA-001").status == "healthy"


def test_voice_reports_draining_and_stale_workers(migrated_engine, tmp_path):
    now_ms = int(time.time() * 1000)
    settings = _settings(
        tmp_path,
        redis_url="redis://redis:6379/0",
        voice_worker_enabled=True,
        voice_worker_secret=VOICE_SECRET,
    )

    draining = FakeRedis(
        workers={
            "voice-a": {
                "url": "ws://voice-a/internal/voice",
                "capacity": 2,
                "last_seen": now_ms,
                "draining": "1",
            },
            "voice-b": {
                "url": "ws://voice-b/internal/voice",
                "capacity": 2,
                "last_seen": now_ms,
                "draining": "1",
            },
        }
    )
    report = _run(settings, migrated_engine, draining)
    voice = _check(report, "VOICE-001")
    assert voice.status == "failed"
    assert voice.details["draining_workers"] == 2
    assert "draining" in voice.summary

    stale = FakeRedis(
        workers={
            "voice-a": {
                "url": "ws://voice-a/internal/voice",
                "capacity": 2,
                "last_seen": now_ms - 60_000,
                "draining": "0",
            }
        }
    )
    report = _run(settings, migrated_engine, stale)
    voice = _check(report, "VOICE-001")
    assert voice.status == "failed"
    assert voice.details["stale_workers"] == 1
    assert "stale heartbeats" in voice.summary


def test_voice_no_workers_is_unavailable(migrated_engine, tmp_path):
    settings = _settings(
        tmp_path,
        redis_url="redis://redis:6379/0",
        voice_worker_enabled=True,
        voice_worker_secret=VOICE_SECRET,
    )
    report = _run(settings, migrated_engine, FakeRedis())
    voice = _check(report, "VOICE-001")
    assert voice.status == "unavailable"
    assert voice.remediation
    assert _check(report, "DB-001").status == "healthy"


def test_knowledge_queue_and_expired_leases(migrated_engine, tmp_path):
    now = FIXED_NOW
    with Session(migrated_engine) as session:
        session.add(
            KnowledgeJob(
                id="job_expired",
                workspace_id="ws_diag",
                document_id="doc_diag",
                status="running",
                available_at=now - timedelta(minutes=2),
                lease_expires_at=now - timedelta(seconds=30),
                created_at=now - timedelta(minutes=2),
                updated_at=now - timedelta(minutes=1),
            )
        )
        session.commit()
    settings = _settings(tmp_path, redis_url="redis://redis:6379/0")
    report = _run(settings, migrated_engine, FakeRedis(queue_depth=1))
    knowledge = _check(report, "KNOWLEDGE-001")
    assert knowledge.status == "failed"
    assert knowledge.details["expired_leases"] == 1
    assert "expired leases" in knowledge.summary

    with Session(migrated_engine) as session:
        job = session.get(KnowledgeJob, "job_expired")
        assert job is not None
        job.status = "queued"
        job.lease_expires_at = None
        job.available_at = now - timedelta(minutes=5)
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis(queue_depth=0))
    knowledge = _check(report, "KNOWLEDGE-001")
    assert knowledge.status == "failed"
    assert "without completing dispatch" in knowledge.summary


def test_knowledge_worker_liveness_probe(tmp_path, migrated_engine):
    settings = _settings(tmp_path, redis_url="redis://redis:6379/0")
    no_worker = run_diagnostics(
        settings=settings,
        engine=migrated_engine,
        redis_factory=lambda _url: FakeRedis(),
        migrations_dir=MIGRATIONS_DIR,
        clock=lambda: FIXED_NOW,
        celery_ping=lambda _timeout: None,
    )
    knowledge = _check(no_worker, "KNOWLEDGE-001")
    assert knowledge.status == "unavailable"
    assert "Celery liveness ping" in knowledge.summary
    assert knowledge.details["celery_workers_responding"] == 0

    responding = run_diagnostics(
        settings=settings,
        engine=migrated_engine,
        redis_factory=lambda _url: FakeRedis(),
        migrations_dir=MIGRATIONS_DIR,
        clock=lambda: FIXED_NOW,
        celery_ping=lambda _timeout: {"worker@host": {"ok": "pong"}},
    )
    knowledge = _check(responding, "KNOWLEDGE-001")
    assert knowledge.status == "healthy"
    assert knowledge.details["celery_workers_responding"] == 1
    assert "responding" in knowledge.summary


def test_knowledge_worker_stopped_is_unavailable(migrated_engine, tmp_path):
    now = FIXED_NOW
    with Session(migrated_engine) as session:
        session.add(
            KnowledgeJob(
                id="job_queued",
                workspace_id="ws_diag",
                document_id="doc_diag",
                status="queued",
                available_at=now - timedelta(seconds=5),
                created_at=now - timedelta(seconds=5),
                updated_at=now - timedelta(seconds=5),
            )
        )
        session.commit()
    settings = _settings(tmp_path, redis_url="redis://redis:6379/0")
    report = _run(settings, migrated_engine, FakeRedis(queue_depth=1))
    knowledge = _check(report, "KNOWLEDGE-001")
    assert knowledge.status == "unavailable"
    assert "worker may be stopped" in knowledge.summary


def test_campaign_dispatch_reports_leases_queue_and_reconciliation(
    migrated_engine, tmp_path
):
    now = FIXED_NOW
    with Session(migrated_engine) as session:
        session.add(
            CampaignDispatchJob(
                id="cdj_expired",
                workspace_id="ws_diag",
                campaign_id="camp_diag",
                contact_id=1,
                status="dialing",
                eligible_at=now - timedelta(minutes=2),
                lease_expires_at=now - timedelta(seconds=30),
                created_at=now - timedelta(minutes=2),
                updated_at=now - timedelta(minutes=1),
            )
        )
        session.commit()
    settings = _settings(tmp_path)
    report = _run(settings, migrated_engine, FakeRedis())
    campaign = _check(report, "CAMPAIGN-001")
    assert campaign.status == "failed"
    assert campaign.details["expired_leases"] == 1
    assert "expired" in campaign.summary

    with Session(migrated_engine) as session:
        job = session.get(CampaignDispatchJob, "cdj_expired")
        assert job is not None
        job.status = "queued"
        job.lease_expires_at = None
        job.claimed_by = None
        job.claim_token = None
        job.created_at = now - timedelta(minutes=5)
        job.updated_at = now - timedelta(minutes=5)
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    campaign = _check(report, "CAMPAIGN-001")
    assert campaign.status == "unavailable"
    assert campaign.details["stalled_queued"] == 1
    assert "worker may be stopped" in campaign.summary

    with Session(migrated_engine) as session:
        job = session.get(CampaignDispatchJob, "cdj_expired")
        assert job is not None
        job.status = "accepted"
        session.add(job)
        session.add(
            CampaignAttempt(
                workspace_id="ws_diag",
                campaign_id="camp_diag",
                contact_id=1,
                job_id="cdj_expired",
                attempt_number=1,
                status="ambiguous",
                created_at=now - timedelta(minutes=3),
                updated_at=now - timedelta(minutes=3),
            )
        )
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    campaign = _check(report, "CAMPAIGN-001")
    assert campaign.status == "unavailable"
    assert campaign.details["ambiguous_attempts"] == 1
    assert "operator reconciliation" in campaign.summary

    with Session(migrated_engine) as session:
        attempt = session.exec(select(CampaignAttempt)).one()
        attempt.status = "failed"
        attempt.updated_at = now
        job = session.get(CampaignDispatchJob, "cdj_expired")
        assert job is not None
        job.status = "blocked"
        job.pause_reason = "consent"
        job.updated_at = now
        session.add(attempt)
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    campaign = _check(report, "CAMPAIGN-001")
    assert campaign.status == "unavailable"
    assert campaign.details["blocked_jobs"] == 1
    assert "blocked" in campaign.summary

    with Session(migrated_engine) as session:
        job = session.get(CampaignDispatchJob, "cdj_expired")
        assert job is not None
        job.status = "terminal"
        job.pause_reason = ""
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    campaign = _check(report, "CAMPAIGN-001")
    assert campaign.status == "healthy"
    assert campaign.details["ambiguous_attempts"] == 0


def test_webhook_delivery_reports_leases_queue_and_review(migrated_engine, tmp_path):
    now = FIXED_NOW
    with Session(migrated_engine) as session:
        session.add(
            WebhookDeliveryJob(
                id="whd_diag",
                workspace_id="ws_diag",
                endpoint_id="wh_diag",
                event_id="evt_diag",
                event="conversation.ended",
                status="running",
                attempts=1,
                max_attempts=3,
                available_at=now - timedelta(minutes=2),
                lease_expires_at=now - timedelta(seconds=30),
                payload={},
                body_created_at=now - timedelta(minutes=2),
                created_at=now - timedelta(minutes=2),
                updated_at=now - timedelta(minutes=1),
            )
        )
        session.commit()
    settings = _settings(tmp_path)
    report = _run(settings, migrated_engine, FakeRedis())
    webhook = _check(report, "WEBHOOK-001")
    assert webhook.status == "failed"
    assert webhook.details["expired_leases"] == 1
    assert "expired" in webhook.summary

    with Session(migrated_engine) as session:
        job = session.get(WebhookDeliveryJob, "whd_diag")
        assert job is not None
        job.status = "queued"
        job.lease_expires_at = None
        job.claim_token = None
        job.claimed_by = None
        job.updated_at = now - timedelta(minutes=5)
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    webhook = _check(report, "WEBHOOK-001")
    assert webhook.status == "unavailable"
    assert webhook.details["stalled_queued"] == 1
    assert "worker may be stopped" in webhook.summary

    with Session(migrated_engine) as session:
        job = session.get(WebhookDeliveryJob, "whd_diag")
        assert job is not None
        job.status = "blocked"
        job.pause_reason = "restore_review"
        job.updated_at = now
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    webhook = _check(report, "WEBHOOK-001")
    assert webhook.status == "unavailable"
    assert webhook.details["blocked_for_review"] == 1
    assert "operator review" in webhook.summary

    with Session(migrated_engine) as session:
        job = session.get(WebhookDeliveryJob, "whd_diag")
        assert job is not None
        job.status = "succeeded"
        job.pause_reason = ""
        job.updated_at = now
        session.add(job)
        session.commit()
    report = _run(settings, migrated_engine, FakeRedis())
    webhook = _check(report, "WEBHOOK-001")
    assert webhook.status == "healthy"
    assert webhook.details["expired_leases"] == 0


def test_optional_integration_partial_configuration_fails(migrated_engine, tmp_path):
    settings = _settings(tmp_path, twilio_account_sid="AC123")
    report = _run(settings, migrated_engine, FakeRedis())
    integrations = _check(report, "INTEGRATIONS-001")
    assert integrations.status == "failed"
    assert "Twilio" in integrations.summary
    assert "AC123" not in json.dumps(report.to_dict())


def test_configuration_validation_failure_is_a_bounded_report(monkeypatch):
    monkeypatch.setenv("ONEONE_ENVIRONMENT", "production")
    monkeypatch.setenv("ONEONE_VOICE_OWNERSHIP_LEASE_SECONDS", "10")
    monkeypatch.setenv("ONEONE_VOICE_WORKER_HEARTBEAT_SECONDS", "5")
    get_settings.cache_clear()
    report = run_diagnostics(settings=None, timeout=0.5, concurrency=2)
    assert report.overall_status == "degraded"
    config = _check(report, "CONFIG-002")
    assert config.status == "failed"
    assert config.details["configuration_loaded"] is False
    assert config.error
    for check in report.checks:
        if check.id in {"APP-001", "CONFIG-002"}:
            continue
        assert check.status == "unavailable"
        assert check.details["blocked_by"] == "CONFIG-002"
    get_settings.cache_clear()


def test_one_hung_check_does_not_hold_the_report(monkeypatch, migrated_engine, tmp_path):
    def slow_storage(_ctx: DiagnosticContext):
        time.sleep(5)
        return diagnostic_checks.ProbeResult(
            status="healthy", summary="should not be used"
        )

    monkeypatch.setattr(diagnostic_checks, "check_storage", slow_storage)
    settings = _settings(tmp_path)
    started = time.monotonic()
    report = _run(settings, migrated_engine, FakeRedis(), timeout=0.5, concurrency=4)
    elapsed = time.monotonic() - started
    assert elapsed < 2.5
    storage = _check(report, "STORAGE-001")
    assert storage.status == "unavailable"
    assert storage.details["timed_out"] is True
    assert _check(report, "APP-001").status == "healthy"
    assert _check(report, "DB-001").status == "healthy"


def test_external_checks_are_opt_in_and_tcp_only(monkeypatch, migrated_engine, tmp_path):
    report = _run(_settings(tmp_path), migrated_engine, FakeRedis())
    assert "EXTERNAL-001" not in [check.id for check in report.checks]

    calls: list[tuple[str, int]] = []

    class FakeConnection:
        def close(self) -> None:
            pass

    def fake_connect(address, timeout=None):
        calls.append((address[0], address[1]))
        return FakeConnection()

    monkeypatch.setattr(diagnostic_checks.socket, "create_connection", fake_connect)
    report = _run(
        _settings(tmp_path, provider_allowed_hosts=["api.openai.com"]),
        migrated_engine,
        FakeRedis(),
        include_external=True,
    )
    external = _check(report, "EXTERNAL-001")
    assert external.status == "healthy"
    assert external.details["paid_or_authenticated_requests"] is False
    assert calls == [("api.openai.com", 443)]


def test_redaction_removes_known_secrets_and_credential_urls():
    redactor = SecretRedactor([SEEDED_SECRET, VOICE_SECRET])
    message = (
        f"connect failed for postgresql://oneone:{SEEDED_SECRET}@db.example.test/oneone "
        f"while using {VOICE_SECRET}; Authorization: Bearer abcdefghijklmnop; "
        "see https://user:password@example.test/path?token=opaque-value "
        "and sk-abcdefghijklmnopqrstuvwxyz012345"
    )
    cleaned = redactor.redact(message)
    assert SEEDED_SECRET not in cleaned
    assert VOICE_SECRET not in cleaned
    assert "user:password" not in cleaned
    assert "opaque-value" not in cleaned
    assert "abcdefghijklmnop" not in cleaned
    assert "sk-abcdefghijklmnopqrstuvwxyz012345" not in cleaned
    assert "[REDACTED]" in cleaned


def test_redaction_removes_quoted_json_credentials():
    redactor = SecretRedactor()
    message = (
        'body={"api_key": "abcdef1234567890", "password": "hunter2xyz", '
        '"authorization": "Bearer abcdefghijklmnop"}'
    )
    cleaned = redactor.redact(message)
    assert "abcdef1234567890" not in cleaned
    assert "hunter2xyz" not in cleaned
    assert "abcdefghijklmnop" not in cleaned
    assert "[REDACTED]" in cleaned


def test_redaction_removes_short_configured_secrets():
    redactor = SecretRedactor(["tok12", "abcd"])
    cleaned = redactor.redact("value is tok12 and abcd here")
    assert "tok12" not in cleaned
    assert "abcd" not in cleaned
    assert "[REDACTED]" in cleaned


def test_probe_exceptions_are_sanitized(monkeypatch, migrated_engine, tmp_path):
    def broken_engine(_ctx):
        raise RuntimeError(
            f"cannot connect to postgresql://oneone:{SEEDED_SECRET}@db/oneone "
            f"with {VOICE_SECRET}"
        )

    monkeypatch.setattr(diagnostic_checks, "_engine_scope", broken_engine)
    settings = _settings(tmp_path, voice_worker_secret=VOICE_SECRET)
    report = _run(settings, migrated_engine, FakeRedis())
    payload = json.dumps(report.to_dict())
    assert SEEDED_SECRET not in payload
    assert VOICE_SECRET not in payload
    assert "[REDACTED]" in payload
    assert _check(report, "DB-001").status in {"failed", "unavailable"}


def test_public_config_has_no_secret_values(tmp_path):
    settings = _settings(
        tmp_path,
        database_url=DATABASE_URL,
        voice_worker_secret=VOICE_SECRET,
        llm_api_key=LLM_KEY,
        embedding_api_key="embedding-secret-123456",
        twilio_account_sid="AC0123456789",
        twilio_auth_token="twilio-auth-secret-123456",
        telnyx_api_key="telnyx-secret-123456",
        telnyx_public_key="telnyx-public-123456",
        smtp_password="smtp-secret-123456",
        telephony_media_token="media-token-123456",
    )
    redactor = SecretRedactor.from_settings(settings)
    config = public_config(settings, redactor)
    payload = json.dumps(config)
    for value in (
        SEEDED_SECRET,
        VOICE_SECRET,
        LLM_KEY,
        "embedding-secret-123456",
        "twilio-auth-secret-123456",
        "telnyx-secret-123456",
        "smtp-secret-123456",
        "media-token-123456",
    ):
        assert value not in payload
    assert config["database_backend"] == "postgresql"
    assert "database_url" not in config
    assert "AC0123456789" not in payload


def test_support_bundle_is_allowlisted_and_has_manifest(migrated_engine, tmp_path):
    now_ms = int(time.time() * 1000)
    settings = _settings(
        tmp_path,
        database_url=DATABASE_URL,
        redis_url="redis://:redis-password@redis:6379/0",
        voice_worker_enabled=True,
        voice_worker_secret=VOICE_SECRET,
        llm_api_key=LLM_KEY,
        embedding_api_key="embedding-secret-123456",
        knowledge_storage_dir=str(tmp_path / "knowledge-storage"),
    )
    redis = FakeRedis(
        workers={
            "voice-a": {
                "url": "ws://voice-a:8100/internal/voice",
                "capacity": 2,
                "last_seen": now_ms,
                "draining": "0",
            }
        }
    )
    report = _run(settings, migrated_engine, redis)
    output_dir = tmp_path / "bundles"
    artifact = write_support_bundle(
        report,
        settings=settings,
        output_dir=output_dir,
        redactor=SecretRedactor.from_settings(settings),
    )
    assert artifact.path.is_file()
    assert artifact.size_bytes < 8 * 1024 * 1024
    with zipfile.ZipFile(artifact.path) as archive:
        names = set(archive.namelist())
        assert {
            "manifest.json",
            "README.txt",
            "diagnostics.json",
            "report.txt",
            "installation.json",
            "migrations.json",
            "config.json",
            "dependencies.json",
            "components.json",
        } <= names
        assert "logs.jsonl" not in names
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["bundle_format"] == "oneone.support-bundle"
        assert manifest["format_version"] == 1
        assert manifest["diagnostic_schema_version"] == "oneone.diagnostics/1"
        assert manifest["tool_version"] == report.tool_version
        assert manifest["generated_at"] == report.generated_at
        assert "provider credentials and API keys" in manifest["omitted_information"]
        assert "manifest.json" in manifest["sections"]
        for name, digest in manifest["entry_sha256"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
        config = json.loads(archive.read("config.json"))
        assert config["database_backend"] == "postgresql"
        assert "database_url" not in config
        for name in names:
            text = archive.read(name).decode("utf-8", errors="replace")
            for secret in (
                SEEDED_SECRET,
                VOICE_SECRET,
                LLM_KEY,
                "embedding-secret-123456",
                "redis-password",
                DATABASE_URL,
            ):
                assert secret not in text, f"{secret} leaked into {name}"
    if os.name == "posix":
        assert stat.S_IMODE(artifact.path.stat().st_mode) == 0o600


def test_support_bundle_accepts_only_safe_structured_logs(migrated_engine, tmp_path):
    settings = _settings(tmp_path)
    report = _run(settings, migrated_engine, FakeRedis())
    logs = tmp_path / "safe.jsonl"
    logs.write_text(
        "\n".join(
            [
                '{"timestamp":"2026-11-12T12:00:00Z","level":"ERROR",'
                '"event":"db.connect.failed","component":"database"}',
                '{"level":"ERROR","message":"postgresql://u:password@host/db"}',
                "not-json",
                '{"level":"INFO","event":"worker.ready","component":"voice"}',
                '{"level":"ERROR","event":"auth.failed","code":"sk-proj-abc123secret456"}',
            ]
        ),
        encoding="utf-8",
    )
    artifact = write_support_bundle(
        report,
        settings=settings,
        output_dir=tmp_path / "bundles",
        logs_path=logs,
        redactor=SecretRedactor.from_settings(settings),
    )
    with zipfile.ZipFile(artifact.path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["logs"]["included"] is True
        assert manifest["logs"]["included_lines"] == 3
        assert manifest["logs"]["skipped_lines"] == 2
        content = archive.read("logs.jsonl").decode()
        assert "db.connect.failed" in content
        assert "worker.ready" in content
        assert "sk-proj" not in content
        assert "[REDACTED]" in content
        assert "password" not in content
        assert "not-json" not in content


def test_bundle_write_failure_cleans_temporary_file(monkeypatch, migrated_engine, tmp_path):
    settings = _settings(tmp_path)
    report = _run(settings, migrated_engine, FakeRedis())
    output_dir = tmp_path / "bundles"

    def fail_replace(*_args, **_kwargs):
        raise OSError("disk full while replacing bundle")

    monkeypatch.setattr(diagnostic_bundle.os, "replace", fail_replace)
    with pytest.raises(BundleError):
        write_support_bundle(
            report,
            settings=settings,
            output_dir=output_dir,
            redactor=SecretRedactor.from_settings(settings),
        )
    assert output_dir.is_dir()
    assert list(output_dir.glob(".oneone-support-*")) == []


def test_bundle_refuses_to_overwrite_explicit_output(migrated_engine, tmp_path):
    settings = _settings(tmp_path)
    report = _run(settings, migrated_engine, FakeRedis())
    output = tmp_path / "existing.zip"
    output.write_bytes(b"do-not-overwrite")
    with pytest.raises(BundleError, match="Refusing to overwrite"):
        write_support_bundle(
            report,
            settings=settings,
            output=output,
            redactor=SecretRedactor.from_settings(settings),
        )


def test_default_check_ids_are_unique_and_ordered(tmp_path):
    checks = default_checks()
    identifiers = [check.id for check in checks]
    assert len(identifiers) == len(set(identifiers))
    assert identifiers[0] == "APP-001"
    assert "EXTERNAL-001" not in identifiers
    context = DiagnosticContext(
        settings=_settings(tmp_path),
        redactor=SecretRedactor(),
        timeout=0.5,
    )
    assert context.timeout == 0.5


def test_report_text_is_readable_and_has_remediation(migrated_engine, tmp_path):
    with migrated_engine.begin() as connection:
        connection.exec_driver_sql("UPDATE alembic_version SET version_num='old'")
    report = _run(_settings(tmp_path), migrated_engine, FakeRedis())
    text = report.to_text()
    assert "OneOne installation diagnostics" in text
    assert "Overall:      DEGRADED" in text
    assert "[FAIL] SCHEMA-001" in text
    assert "Remediation:" in text
    assert report.overall_status == "degraded"


def test_license_check_reports_admission_state(migrated_engine, tmp_path):
    from app.models import AppLicenseIdentity

    AppLicenseIdentity.__table__.create(migrated_engine)

    strict = _run(_settings(tmp_path, license_dev_mode=False), migrated_engine, FakeRedis())
    blocked = _check(strict, "LICENSE-001")
    assert blocked.status == "failed"
    assert blocked.details["admission_allowed"] is False
    assert blocked.details["reason"] == "missing"
    assert blocked.error == "missing"
    # No signed entitlement or key material is exposed.
    assert "signed_entitlement" not in json.dumps(strict.to_dict())

    development = _run(
        _settings(tmp_path, license_dev_mode=True), migrated_engine, FakeRedis()
    )
    assert _check(development, "LICENSE-001").status == "unconfigured"
