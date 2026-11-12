"""Concurrency behaviour for activation and renewal.

SQLite tests run against a file database so ``BEGIN IMMEDIATE`` serializes
writers across threads. When ``ONEONE_TEST_POSTGRES_URL`` is set, the same tests
also run against PostgreSQL using the advisory lock path.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import Session, select

from license_service.config import Settings, normalize_database_url
from license_service.db import create_all, create_db_engine
from license_service.models import LicensePass
from license_service.service import LicenseService, ServiceError

INSTALLATION = "inst_" + "c" * 32
IS_POSTGRES = bool(os.environ.get("ONEONE_TEST_POSTGRES_URL"))


def _service_for(settings: Settings, keyring, clock, url: str) -> LicenseService:
    engine = create_db_engine(url)
    if not IS_POSTGRES:
        create_all(engine)
    return LicenseService(settings=settings, keyring=keyring, engine=engine, clock=clock)


def run_concurrently(callables):
    with ThreadPoolExecutor(max_workers=len(callables)) as pool:
        futures = [pool.submit(callable_) for callable_ in callables]
        return [future.result() for future in futures]


def test_concurrent_activation_of_one_token_binds_once(service, clock):
    issued = service.issue_pass(7)

    def attempt(index: int) -> str:
        try:
            result = service.activate(
                issued.token, INSTALLATION, f"req-conc-{index:04d}"
            )
            return result.entitlement_id
        except ServiceError as exc:  # pragma: no cover - serialized path should not hit
            return f"error:{exc.code}"

    outcomes = run_concurrently([lambda i=i: attempt(i) for i in range(4)])
    successes = [value for value in outcomes if not value.startswith("error:")]
    assert len(set(successes)) == 1
    with Session(service.engine) as session:
        rows = session.exec(
            select(LicensePass).where(LicensePass.id == issued.pass_id)
        ).one()
    assert rows.installation_id == INSTALLATION
    assert rows.status == "activated"


def test_concurrent_activation_of_two_passes_consumes_one(service, engine):
    first = service.issue_pass(7)
    second = service.issue_pass(7)

    def attempt(token: str) -> str:
        try:
            return service.activate(token, INSTALLATION, f"req-{token[-8:]}").entitlement_id
        except ServiceError as exc:
            return f"error:{exc.code}"

    outcomes = run_concurrently(
        [lambda: attempt(first.token), lambda: attempt(second.token)]
    )
    successes = [value for value in outcomes if not value.startswith("error:")]
    failures = [value for value in outcomes if value.startswith("error:")]
    assert len(successes) == 1
    assert failures == ["error:renewal_required"]
    pass_ids = {first.token: first.pass_id, second.token: second.pass_id}
    rejected_token = first.token if outcomes[0].startswith("error:") else second.token
    with Session(engine) as session:
        rejected = session.get(LicensePass, pass_ids[rejected_token])
    assert rejected.status == "issued"
    assert rejected.installation_id is None


def test_concurrent_renewals_apply_each_pass_once(service, clock, engine):
    initial = service.issue_pass(7)
    result = service.activate(initial.token, INSTALLATION, "req-init-0001")
    base_expiry = result.expires_at
    renewals = [service.issue_pass(7), service.issue_pass(7)]

    def renew(token: str, index: int) -> str:
        try:
            return str(
                service.renew(token, INSTALLATION, f"req-renew-{index:04d}").expires_at
            )
        except ServiceError as exc:  # pragma: no cover
            return f"error:{exc.code}"

    outcomes = run_concurrently(
        [lambda: renew(renewals[0].token, 0), lambda: renew(renewals[1].token, 1)]
    )
    assert all(not value.startswith("error:") for value in outcomes)
    final = max(outcomes)
    import datetime as dt

    expected = base_expiry + dt.timedelta(days=14)
    assert dt.datetime.fromisoformat(final).astimezone(dt.UTC) == expected
    with Session(engine) as session:
        consumed = session.exec(select(LicensePass)).all()
    assert all(row.status == "activated" for row in consumed)


@pytest.mark.skipif(not IS_POSTGRES, reason="set ONEONE_TEST_POSTGRES_URL to run")
def test_postgres_concurrent_activation(settings, keyring, clock):
    import secrets

    url = normalize_database_url(os.environ["ONEONE_TEST_POSTGRES_URL"])
    pg_settings = settings.model_copy(update={"database_url": url, "environment": "test"})
    engine = create_db_engine(url)
    create_all(engine)
    postgres_service = LicenseService(
        settings=pg_settings, keyring=keyring, engine=engine, clock=clock
    )
    issued = postgres_service.issue_pass(7)
    # A unique installation per run keeps repeated local runs independent.
    installation = "inst_" + secrets.token_hex(16)

    def attempt(index: int) -> str:
        try:
            return postgres_service.activate(
                issued.token, installation, f"req-pg-{index:04d}"
            ).entitlement_id
        except ServiceError as exc:  # pragma: no cover
            return f"error:{exc.code}"

    outcomes = run_concurrently([lambda i=i: attempt(i) for i in range(4)])
    successes = [value for value in outcomes if not value.startswith("error:")]
    assert len(successes) == 4
    assert len(set(successes)) == 1
