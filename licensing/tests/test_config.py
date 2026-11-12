"""Production configuration guards for the licensing service."""

import pytest
from pydantic import ValidationError

from license_service.config import Settings

_STRONG = "a" * 32


def _production(**overrides):
    values = {
        "environment": "production",
        "admin_token": _STRONG,
        "signing_keyring_file": "/etc/oneone/keyring.json",
        "database_url": "postgresql+psycopg://oneone:secret@db/oneone_licensing",
    }
    values.update(overrides)
    return Settings(**values)


def test_production_rejects_short_admin_token():
    with pytest.raises(ValidationError):
        _production(admin_token="short")
    with pytest.raises(ValidationError):
        _production(admin_token="")


def test_production_accepts_strong_admin_token():
    assert _production().is_production is True
