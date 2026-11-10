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
