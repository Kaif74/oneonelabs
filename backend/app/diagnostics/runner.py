"""Bounded execution and report assembly for installation diagnostics."""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.diagnostics.checks import (
    CheckSpec,
    DiagnosticContext,
    default_checks,
    load_settings_or_error,
)
from app.diagnostics.identity import application_version, build_identity
from app.diagnostics.models import (
    DIAGNOSTIC_SCHEMA_VERSION,
    REDACTION_POLICY_VERSION,
    CheckResult,
    DiagnosticReport,
)
from app.diagnostics.redaction import SecretRedactor
from app.limits import redis_client

# Absolute wall-clock ceiling for one diagnostics run, independent of how many
# checks are configured, so one hung probe cannot extend the run without bound.
MAX_WALL_SECONDS = 300.0

MAX_TIMEOUT_SECONDS = 30.0
MIN_TIMEOUT_SECONDS = 0.5
MAX_CONCURRENCY = 8

LIMITATIONS: tuple[str, ...] = (
    "Local, read-only checks only; no paid provider requests, carrier calls, or resource creation.",
    "Schema checks read the migration revision and never apply migrations.",
    "Optional provider TCP connectivity is excluded unless --external is passed; it does not "
    "authenticate or prove account, quota, or model access.",
    "Knowledge worker liveness is probed with a bounded Celery ping by the CLI; queue depth "
    "and durable job leases are reported alongside it, and callers without a ping fall back "
    "to queue and lease evidence.",
    "Voice worker readiness is read from the shared Redis registry; development without Redis "
    "uses a process-local registry.",
)


def _now_iso(clock: Callable[[], datetime]) -> str:
    value = clock()
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _bounded_int(value: Any, *, minimum: int, maximum: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _bounded_timeout(value: Any, default: float = 3.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, parsed))


def _timeout_result(spec: CheckSpec, timeout: float, *, started: bool) -> CheckResult:
    return CheckResult(
        id=spec.id,
        component=spec.component,
        title=spec.title,
        status="unavailable",
        duration_ms=timeout * 1000 if started else 0.0,
        summary=(
            f"Check did not finish within {timeout:g}s."
            if started
            else "Check could not start within the collection deadline."
        ),
        remediation=(
            "Inspect the dependency or network path for this check, then re-run diagnostics. "
            "Other checks were allowed to finish."
        ),
        depends_on=spec.depends_on,
        details={"timed_out": True, "started": started},
    )


def _run_bounded(
    specs: list[CheckSpec],
    ctx: DiagnosticContext,
    *,
    timeout: float,
    concurrency: int,
) -> list[CheckResult]:
    if not specs:
        return []
    results: dict[str, CheckResult] = {}
    started_at: dict[str, float] = {}
    condition = threading.Condition()
    slots = threading.BoundedSemaphore(concurrency)

    def worker(spec: CheckSpec) -> None:
        with slots:
            with condition:
                if spec.id in results:
                    return
                started_at[spec.id] = time.monotonic()
                condition.notify_all()
            probe_started = time.monotonic()
            try:
                outcome = spec.probe(ctx)
                result = CheckResult(
                    id=spec.id,
                    component=spec.component,
                    title=spec.title,
                    status=outcome.status,
                    duration_ms=(time.monotonic() - probe_started) * 1000,
                    summary=outcome.summary,
                    remediation=outcome.remediation,
                    depends_on=spec.depends_on,
                    details=outcome.details,
                    error=outcome.error,
                )
            except BaseException as exc:  # noqa: BLE001 - one check must not abort the run
                result = CheckResult(
                    id=spec.id,
                    component=spec.component,
                    title=spec.title,
                    status="failed",
                    duration_ms=(time.monotonic() - probe_started) * 1000,
                    summary="The check failed unexpectedly.",
                    remediation=(
                        "Re-run with --json and review the error. This is a diagnostics "
                        "failure, not a customer-data operation."
                    ),
                    depends_on=spec.depends_on,
                    details={"unexpected_error": True},
                    error=ctx.redactor.redact(f"{type(exc).__name__}: {exc}"),
                )
            with condition:
                if spec.id not in results:
                    results[spec.id] = result
                condition.notify_all()

    threads = [
        threading.Thread(
            target=worker,
            args=(spec,),
            name=f"oneone-diag-{spec.id}",
            daemon=True,
        )
        for spec in specs
    ]
    for thread in threads:
        thread.start()

    deadline = time.monotonic() + min(
        MAX_WALL_SECONDS,
        timeout * max(1, math.ceil(len(specs) / concurrency)) + 1.0,
    )
    timed_out: set[str] = set()
    with condition:
        while len(results) < len(specs):
            now = time.monotonic()
            for spec in specs:
                if spec.id in results or spec.id in timed_out:
                    continue
                check_started = started_at.get(spec.id)
                if check_started is not None and now - check_started >= timeout:
                    results[spec.id] = _timeout_result(spec, timeout, started=True)
                    timed_out.add(spec.id)
            if now >= deadline:
                for spec in specs:
                    if spec.id not in results:
                        results[spec.id] = _timeout_result(
                            spec, timeout, started=spec.id in started_at
                        )
                break
            condition.wait(min(0.1, max(0.01, deadline - now)))

    return [
        results.get(spec.id) or _timeout_result(spec, timeout, started=False) for spec in specs
    ]


def _installation_details(
    settings: Any,
    redactor: SecretRedactor,
    checks: tuple[CheckResult, ...],
) -> dict[str, Any]:
    installation = build_identity(settings, redactor=redactor)
    by_id = {check.id: check for check in checks}
    schema = by_id.get("SCHEMA-001")
    database = by_id.get("DB-001")
    installation["schema"] = {
        "current_revision": (schema.details.get("current_revision") if schema else None),
        "head_revision": (schema.details.get("head_revision") if schema else None),
        "pending": (schema.details.get("pending") if schema else None),
    }
    installation["database_backend"] = (
        database.details.get("backend") if database is not None else None
    )
    return installation


def _configuration_failure_report(
    exc: BaseException,
    *,
    timeout: float,
    concurrency: int,
    redactor: SecretRedactor,
    clock: Callable[[], datetime],
) -> DiagnosticReport:
    started = time.monotonic()
    identity = build_identity(
        SimpleNamespace(
            environment=os.getenv("ONEONE_ENVIRONMENT", "unknown"),
            build_version=os.getenv("ONEONE_BUILD_VERSION", ""),
            build_commit=os.getenv("ONEONE_BUILD_COMMIT", ""),
        ),
        redactor=redactor,
    )
    error = redactor.redact(f"{type(exc).__name__}: {exc}")
    checks: list[CheckResult] = []
    for spec in default_checks():
        if spec.id == "APP-001":
            checks.append(
                CheckResult(
                    id="APP-001",
                    component="application",
                    title="Application and build identity",
                    status="healthy",
                    duration_ms=0.0,
                    summary=f"{identity['application']} {identity['version']}",
                    details=identity,
                )
            )
        elif spec.id == "CONFIG-002":
            checks.append(
                CheckResult(
                    id="CONFIG-002",
                    component="configuration",
                    title="Ownership timing and capacity relationships",
                    status="failed",
                    duration_ms=0.0,
                    summary="Configuration could not be loaded; the application would not start.",
                    remediation=(
                        "Fix the invalid ONEONE_* setting reported in the error, then re-run "
                        "python -m app.diagnostics check."
                    ),
                    details={"configuration_loaded": False},
                    error=error,
                )
            )
        else:
            checks.append(
                CheckResult(
                    id=spec.id,
                    component=spec.component,
                    title=spec.title,
                    status="unavailable",
                    duration_ms=0.0,
                    summary="Not run because installation configuration could not be loaded.",
                    remediation="Fix the configuration error above, then re-run diagnostics.",
                    depends_on=("CONFIG-002",),
                    details={"blocked_by": "CONFIG-002"},
                )
            )
    return DiagnosticReport(
        environment=str(identity.get("environment") or "unknown"),
        duration_ms=(time.monotonic() - started) * 1000,
        checks=tuple(checks),
        installation=identity,
        limitations=LIMITATIONS
        + ("Checks that require configuration were skipped because settings did not load.",),
        tool_version=application_version(),
        generated_at=_now_iso(clock),
    )


def run_diagnostics(
    *,
    settings: Any | None = None,
    timeout: float = 3.0,
    concurrency: int = 4,
    include_external: bool = False,
    engine=None,
    redis_factory: Callable[[str], Any] = redis_client,
    celery_ping: Callable[[float], Any] | None = None,
    migrations_dir: Path | None = None,
    redactor: SecretRedactor | None = None,
    clock: Callable[[], datetime] | None = None,
) -> DiagnosticReport:
    """Run all local checks with bounded concurrency and per-check deadlines."""

    timeout = _bounded_timeout(timeout)
    concurrency = _bounded_int(
        concurrency, minimum=1, maximum=MAX_CONCURRENCY, default=4
    )
    clock = clock or (lambda: datetime.now(UTC))
    started = time.monotonic()

    if settings is None:
        loaded, load_error = load_settings_or_error()
    else:
        loaded, load_error = settings, None
    if loaded is None:
        error_redactor = redactor or SecretRedactor.from_settings(None)
        return _configuration_failure_report(
            load_error or RuntimeError("Settings could not be loaded"),
            timeout=timeout,
            concurrency=concurrency,
            redactor=error_redactor,
            clock=clock,
        )

    active_redactor = redactor or SecretRedactor.from_settings(loaded)
    context = DiagnosticContext(
        settings=loaded,
        redactor=active_redactor,
        timeout=timeout,
        include_external=include_external,
        engine=engine,
        redis_factory=redis_factory,
        celery_ping=celery_ping,
        migrations_dir=migrations_dir
        or (Path(__file__).resolve().parents[2] / "migrations"),
        now=clock,
    )
    specs = default_checks(include_external=include_external)
    checks = tuple(
        _run_bounded(specs, context, timeout=timeout, concurrency=concurrency)
    )
    installation = _installation_details(loaded, active_redactor, checks)
    return DiagnosticReport(
        environment=str(getattr(loaded, "environment", "unknown")),
        duration_ms=(time.monotonic() - started) * 1000,
        checks=checks,
        installation=installation,
        limitations=LIMITATIONS,
        tool_version=application_version(),
        generated_at=_now_iso(clock),
        schema_version=DIAGNOSTIC_SCHEMA_VERSION,
        redaction_policy=REDACTION_POLICY_VERSION,
    )
