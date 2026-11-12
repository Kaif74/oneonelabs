"""Application/build identity and dependency versions for diagnostics."""

from __future__ import annotations

import importlib.metadata
import platform
import sys
import tomllib
from pathlib import Path
from typing import Any

_APPLICATION = "oneone-backend"
_DEPENDENCIES = (
    "fastapi",
    "uvicorn",
    "sqlmodel",
    "sqlalchemy",
    "alembic",
    "pydantic",
    "pydantic-settings",
    "psycopg",
    "psycopg-binary",
    "redis",
    "celery",
    "cryptography",
    "httpx",
    "jsonschema",
    "pgvector",
    "websockets",
)


def application_version() -> str:
    try:
        return importlib.metadata.version(_APPLICATION)
    except importlib.metadata.PackageNotFoundError:
        pass
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    try:
        with pyproject.open("rb") as handle:
            project = tomllib.load(handle).get("project", {})
        version = project.get("version")
        if isinstance(version, str) and version:
            return version
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return "unknown"


def build_identity(settings: Any, *, redactor) -> dict[str, Any]:
    version = application_version()
    build_version = str(getattr(settings, "build_version", "") or "")
    build_commit = str(getattr(settings, "build_commit", "") or "")
    identity: dict[str, Any] = {
        "application": _APPLICATION,
        "version": version,
        "build_version": redactor.redact(build_version, max_length=120) or None,
        "build_commit": redactor.redact(build_commit, max_length=120) or None,
        "environment": redactor.redact(getattr(settings, "environment", ""), max_length=40),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "diagnostic_schema_version": "oneone.diagnostics/1",
    }
    return identity


def dependency_versions() -> dict[str, str]:
    versions: dict[str, str] = {"python": sys.version.split()[0]}
    for name in _DEPENDENCIES:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "not-installed"
    return versions
