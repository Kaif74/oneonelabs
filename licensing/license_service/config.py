"""Service settings with production fail-closed validation."""

from __future__ import annotations

import re
from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_RELEASE_PATTERN = re.compile(r"^[A-Za-z0-9*._-]{1,64}$")
_TOKEN_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def normalize_database_url(value: str) -> str:
    """Normalize driver aliases so psycopg 3 is always used for PostgreSQL."""
    url = value.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def is_sqlite_url(value: str) -> bool:
    return normalize_database_url(value).startswith("sqlite")


class Settings(BaseSettings):
    """Environment-driven settings.

    Prefix: ``ONEONE_LICENSE_``.  Production refuses to start without an admin
    token, a signing keyring, and a non-SQLite database.
    """

    model_config = SettingsConfigDict(
        env_prefix="ONEONE_LICENSE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "OneOne Licensing Service"
    environment: str = "development"
    database_url: str = "sqlite:///./licensing.db"
    admin_token: str = ""
    signing_keyring_file: str = ""
    active_kid: str = ""
    release: str = "oneone-1"
    pass_token_prefix: str = "oneone_act_"
    max_request_bytes: int = Field(default=16_384, ge=1024, le=10_000_000)
    activation_rate_limit: int = Field(default=60, ge=0, le=100_000)
    log_level: str = "INFO"

    @field_validator("environment")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("database_url")
    @classmethod
    def _normalize_database(cls, value: str) -> str:
        url = normalize_database_url(value)
        if not url:
            raise ValueError("database_url must not be empty")
        return url

    @field_validator("release")
    @classmethod
    def _validate_release(cls, value: str) -> str:
        release = value.strip()
        if not _RELEASE_PATTERN.fullmatch(release):
            raise ValueError("release must be 1-64 characters of [A-Za-z0-9*._-]")
        return release

    @field_validator("pass_token_prefix")
    @classmethod
    def _validate_token_prefix(cls, value: str) -> str:
        prefix = value.strip()
        if not _TOKEN_PREFIX_PATTERN.fullmatch(prefix):
            raise ValueError("pass_token_prefix must be 1-32 URL-safe characters")
        return prefix

    @field_validator("signing_keyring_file", "active_kid")
    @classmethod
    def _strip_paths(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _production_fail_closed(self) -> Settings:
        if self.environment != "production":
            return self
        if not self.admin_token.strip():
            raise ValueError("production requires ONEONE_LICENSE_ADMIN_TOKEN")
        if len(self.admin_token.strip()) < 32:
            raise ValueError(
                "production requires ONEONE_LICENSE_ADMIN_TOKEN of at least 32 characters"
            )
        if not self.signing_keyring_file:
            raise ValueError("production requires ONEONE_LICENSE_SIGNING_KEYRING_FILE")
        if is_sqlite_url(self.database_url):
            raise ValueError("production requires a non-SQLite database_url")
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
