"""Shared fixtures for licensing service tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from license_service.config import Settings
from license_service.db import create_all, create_db_engine
from license_service.service import LicenseService
from license_service.signing import load_keyring, write_keypair_files

TEST_ADMIN_TOKEN = "test-admin-token-0123456789abcdef"


class MutableClock:
    """Deterministic clock for activation/renewal boundary tests."""

    def __init__(self, start: datetime):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def set(self, value: datetime) -> None:
        self.current = value

    def advance(self, **kwargs: float) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


@pytest.fixture()
def clock() -> MutableClock:
    return MutableClock(datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC))


@pytest.fixture()
def key_material(tmp_path):
    private_path, public_path, public_b64 = write_keypair_files("lic-test", tmp_path)
    return {
        "kid": "lic-test",
        "private_path": private_path,
        "public_path": public_path,
        "public_b64": public_b64,
    }


@pytest.fixture()
def settings(tmp_path, key_material) -> Settings:
    database = (tmp_path / "licensing.db").as_posix()
    return Settings(
        environment="test",
        database_url=f"sqlite:///{database}",
        admin_token=TEST_ADMIN_TOKEN,
        signing_keyring_file=str(key_material["private_path"]),
        active_kid="",
        release="oneone-1",
    )


@pytest.fixture()
def keyring(settings: Settings):
    return load_keyring(settings.signing_keyring_file, settings.active_kid)


@pytest.fixture()
def engine(settings: Settings):
    created = create_db_engine(settings.database_url)
    create_all(created)
    return created


@pytest.fixture()
def service(settings, keyring, engine, clock) -> LicenseService:
    return LicenseService(settings=settings, keyring=keyring, engine=engine, clock=clock)


@pytest.fixture()
def app(settings, keyring, engine):
    from license_service.api import create_app

    return create_app(settings=settings, engine=engine, keyring=keyring)


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client
