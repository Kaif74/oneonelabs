"""Stable result and report models for installation diagnostics.

The public JSON contract is versioned separately from the application version.
Fields are added only in backward-compatible ways; consumers must ignore unknown
keys. Check identifiers are stable and must not be reused for a different check.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

DIAGNOSTIC_SCHEMA_VERSION = "oneone.diagnostics/1"
REDACTION_POLICY_VERSION = "oneone.diagnostics.redaction/1"

CheckStatus = Literal["healthy", "failed", "unavailable", "unconfigured"]
STATUSES: tuple[CheckStatus, ...] = ("healthy", "failed", "unavailable", "unconfigured")

_STATUS_LABELS: dict[CheckStatus, str] = {
    "healthy": "OK",
    "failed": "FAIL",
    "unavailable": "UNAVAILABLE",
    "unconfigured": "UNCONFIGURED",
}


def _json_value(value: Any, *, depth: int = 0) -> Any:
    """Return a bounded JSON-safe value without leaking arbitrary object reprs."""

    if depth > 6:
        return "[truncated]"
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, str) and len(value) > 1000:
            return value[:997] + "..."
        return value
    if isinstance(value, (list, tuple)):
        return [_json_value(item, depth=depth + 1) for item in list(value)[:50]]
    if isinstance(value, dict):
        return {
            str(key)[:80]: _json_value(item, depth=depth + 1)
            for key, item in list(value.items())[:50]
        }
    return "[unsupported]"


@dataclass(frozen=True)
class CheckResult:
    """One bounded diagnostic check."""

    id: str
    component: str
    title: str
    status: CheckStatus
    duration_ms: float
    summary: str
    remediation: str | None = None
    depends_on: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "component": self.component,
            "title": self.title,
            "status": self.status,
            "duration_ms": round(max(0.0, float(self.duration_ms)), 3),
            "summary": self.summary,
        }
        if self.depends_on:
            result["depends_on"] = list(self.depends_on)
        if self.remediation:
            result["remediation"] = self.remediation
        if self.details:
            result["details"] = _json_value(self.details)
        if self.error:
            result["error"] = self.error
        return result


@dataclass(frozen=True)
class DiagnosticReport:
    """Versioned, redacted report intended for operators and support sharing."""

    environment: str
    duration_ms: float
    checks: tuple[CheckResult, ...]
    installation: dict[str, Any]
    limitations: tuple[str, ...]
    tool_version: str = "unknown"
    generated_at: str = ""
    schema_version: str = DIAGNOSTIC_SCHEMA_VERSION
    redaction_policy: str = REDACTION_POLICY_VERSION

    @property
    def summary(self) -> dict[str, int]:
        counts = {status: 0 for status in STATUSES}
        for check in self.checks:
            counts[check.status] += 1
        counts["total"] = len(self.checks)
        return counts

    @property
    def overall_status(self) -> str:
        summary = self.summary
        return "degraded" if summary["failed"] or summary["unavailable"] else "healthy"

    @property
    def exit_code(self) -> int:
        return 0 if self.overall_status == "healthy" else 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tool_version": self.tool_version,
            "generated_at": self.generated_at,
            "environment": self.environment,
            "overall_status": self.overall_status,
            "duration_ms": round(max(0.0, float(self.duration_ms)), 3),
            "summary": self.summary,
            "installation": _json_value(self.installation),
            "redaction": {
                "policy": self.redaction_policy,
                "applied": True,
                "omitted": OMITTED_INFORMATION,
            },
            "limitations": list(self.limitations),
            "checks": [check.to_dict() for check in self.checks],
        }

    def to_text(self) -> str:
        summary = self.summary
        lines = [
            f"OneOne installation diagnostics  (report {self.schema_version})",
            f"Tool version: {self.tool_version}",
            f"Generated:    {self.generated_at}",
            f"Environment:  {self.environment}",
            (
                "Overall:      "
                f"{self.overall_status.upper()}  "
                f"({self.duration_ms / 1000:.2f}s, {summary['total']} checks)"
            ),
            (
                "Summary:      "
                f"{summary['healthy']} healthy, {summary['failed']} failed, "
                f"{summary['unavailable']} unavailable, "
                f"{summary['unconfigured']} unconfigured"
            ),
            "",
        ]
        for check in self.checks:
            label = _STATUS_LABELS[check.status]
            lines.append(
                f"[{label}] {check.id}  {check.title} ({check.duration_ms:.0f} ms)"
            )
            lines.append(f"    {check.summary}")
            if check.remediation:
                lines.append(f"    Remediation: {check.remediation}")
            if check.error and check.error not in check.summary:
                lines.append(f"    Error: {check.error}")
        if self.limitations:
            lines.append("")
            lines.append("Notes:")
            for limitation in self.limitations:
                lines.append(f"- {limitation}")
        return "\n".join(lines)


OMITTED_INFORMATION: tuple[str, ...] = (
    "provider credentials and API keys",
    "session cookies, bearer tokens, and activation tokens",
    "signing and encryption keys",
    "database and Redis connection strings",
    "customer prompts, conversations, transcripts, and recordings",
    "uploaded documents and knowledge source material",
    "raw environment variable dumps",
    "unstructured application logs",
)


def counts_for_checks(checks: tuple[CheckResult, ...]) -> dict[str, int]:
    counts = {status: 0 for status in STATUSES}
    for check in checks:
        counts[check.status] += 1
    counts["total"] = len(checks)
    return counts
