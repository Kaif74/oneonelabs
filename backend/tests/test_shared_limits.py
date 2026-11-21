import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.limits import redis_client, runtime_turn_lock, shared_limit


def test_production_requires_shared_limits(monkeypatch):
    settings = get_settings().model_copy(update={"environment": "production", "redis_url": ""})
    monkeypatch.setattr("app.limits.get_settings", lambda: settings)
    with pytest.raises(HTTPException) as error:
        shared_limit("test", 2, 10)
    assert error.value.status_code == 503


def test_atomic_redis_admission_and_runtime_lock(monkeypatch):
    url = os.getenv("ONEONE_TEST_REDIS_URL", "")
    if not url:
        pytest.skip("Set ONEONE_TEST_REDIS_URL to a local verification Redis")
    settings = get_settings().model_copy(update={"redis_url": url})
    monkeypatch.setattr("app.limits.get_settings", lambda: settings)
    key = f"verification:{uuid4().hex}"

    def attempt(_):
        try:
            return shared_limit(key, 5, 2)
        except HTTPException as error:
            assert error.status_code == 429
            assert int(error.headers["Retry-After"]) > 0
            return False

    with ThreadPoolExecutor(max_workers=16) as pool:
        assert sum(pool.map(attempt, range(40))) == 5
    with runtime_turn_lock(key):
        with pytest.raises(HTTPException) as error:
            with runtime_turn_lock(key):
                pass
        assert error.value.status_code == 409
    with runtime_turn_lock(key):
        assert redis_client(url).ping()


def test_redis_outage_fails_closed(monkeypatch):
    from redis import ConnectionError

    class Offline:
        def eval(self, *args):
            raise ConnectionError("offline")

    settings = get_settings().model_copy(update={"redis_url": "redis://unavailable"})
    monkeypatch.setattr("app.limits.get_settings", lambda: settings)
    monkeypatch.setattr("app.limits.redis_client", lambda _: Offline())
    with pytest.raises(HTTPException) as error:
        shared_limit("test", 2, 10)
    assert error.value.status_code == 503


def test_voice_admission_is_atomic_across_workers_and_preserves_new_generations(monkeypatch):
    from app import voice_registry as registry

    url = os.getenv("ONEONE_TEST_REDIS_URL", "")
    if not url:
        pytest.skip("Set ONEONE_TEST_REDIS_URL to a local verification Redis")
    settings = get_settings().model_copy(update={"redis_url": url})
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    prefix = uuid4().hex
    workers = [f"voice-{prefix}-{i}" for i in range(2)]
    admissions = []
    try:
        for worker in workers:
            registry.register_worker(worker, "ws://localhost/internal/voice", 2)

        def attempt(i):
            session_id, workspace_id = f"s-{prefix}-{i}", f"ws-{prefix}-{i % 3}"
            try:
                item = registry.admit_voice_session(
                    session_id,
                    workspace_id,
                    workspace_limit=2,
                    installation_limit=3,
                    lease_seconds=20,
                    candidate_ids=workers,
                    generation_floor=10000000000,
                )
                return session_id, workspace_id, item
            except registry.VoiceAdmissionError:
                return None

        with ThreadPoolExecutor(max_workers=12) as pool:
            admissions = [item for item in pool.map(attempt, range(24)) if item]
        assert len(admissions) == 3
        assert all(registry.worker_active_count(worker) <= 2 for worker in workers)
        assert all(sum(other[1] == item[1] for other in admissions) <= 2 for item in admissions)
        session_id, workspace_id, old = admissions.pop()
        assert old.generation > 10000000000
        assert registry.release_voice_session(session_id, old.worker_id, old.generation)
        new = registry.admit_voice_session(
            session_id,
            workspace_id,
            workspace_limit=2,
            installation_limit=3,
            lease_seconds=20,
            candidate_ids=workers,
        )
        admissions.append((session_id, workspace_id, new))
        assert not registry.release_voice_session(session_id, old.worker_id, old.generation)
        assert registry.verify_voice_session(session_id, new.worker_id, new.generation)
        assert registry.consume_assignment_proof(prefix)
        assert not registry.consume_assignment_proof(prefix)
    finally:
        for session_id, _, item in admissions:
            registry.release_voice_session(session_id, item.worker_id, item.generation)
        for worker in workers:
            registry.unregister_worker(worker)


def test_redis_worker_pool_includes_ringing_reservations(monkeypatch):
    import app.voice_registry as registry

    url = os.getenv("ONEONE_TEST_REDIS_URL", "")
    if not url:
        pytest.skip("Set ONEONE_TEST_REDIS_URL to a disposable Redis")
    settings = get_settings().model_copy(update={"redis_url": url, "voice_worker_enabled": True})
    monkeypatch.setattr(registry, "get_settings", lambda: settings)
    prefix = "reservation-test-" + uuid4().hex
    registry.register_worker(prefix, "ws://worker/internal", 1)
    admission = None
    try:
        registry.reserve_voice_capacity(
            prefix, prefix, workspace_limit=2, installation_limit=10, lease_seconds=20
        )
        with pytest.raises(registry.VoiceAdmissionError) as error:
            registry.reserve_voice_capacity(
                prefix + "other", prefix, workspace_limit=2, installation_limit=10, lease_seconds=20
            )
        assert error.value.reason == "worker_capacity"
        with pytest.raises(registry.VoiceAdmissionError):
            registry.admit_voice_session(
                prefix + "browser",
                prefix,
                workspace_limit=2,
                installation_limit=10,
                lease_seconds=20,
            )
        admission = registry.admit_voice_session(
            prefix, prefix, workspace_limit=2, installation_limit=10, lease_seconds=20
        )
        assert registry.worker_active_count(prefix) == 1
    finally:
        if admission:
            registry.release_voice_session(prefix, admission.worker_id, admission.generation)
        registry.release_voice_reservation(prefix, prefix)
        registry.unregister_worker(prefix)
