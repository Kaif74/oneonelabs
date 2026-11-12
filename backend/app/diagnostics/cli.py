"""Command-line entry point for OneOne installation diagnostics."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from app.diagnostics.bundle import BundleArtifact, BundleError, write_support_bundle
from app.diagnostics.identity import application_version
from app.diagnostics.models import DIAGNOSTIC_SCHEMA_VERSION
from app.diagnostics.redaction import SecretRedactor
from app.diagnostics.runner import run_diagnostics


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Per-check timeout in seconds (0.5-30; default 3).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Maximum concurrent checks (1-8; default 4).",
    )
    parser.add_argument(
        "--external",
        action="store_true",
        help="Also run DNS/TCP-only allowlisted provider connectivity checks.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.diagnostics",
        description=(
            "Read-only OneOne installation diagnostics and redacted support bundles. "
            f"Report schema: {DIAGNOSTIC_SCHEMA_VERSION}."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {application_version()} ({DIAGNOSTIC_SCHEMA_VERSION})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser(
        "check",
        help="Run local installation checks.",
        description="Run bounded, read-only local installation checks.",
    )
    _add_common(check)
    check.add_argument(
        "--json",
        action="store_true",
        help="Print the versioned JSON report instead of readable text.",
    )

    bundle = subparsers.add_parser(
        "bundle",
        help="Generate a redacted support archive.",
        description=(
            "Run diagnostics and write a bounded, allowlisted support archive. "
            "Raw logs are excluded unless --logs points at safe structured JSONL."
        ),
    )
    _add_common(bundle)
    bundle.add_argument(
        "--output-dir",
        type=Path,
        default=Path("support-bundles"),
        help="Directory for the generated archive (default: ./support-bundles).",
    )
    bundle.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Exact archive path. Existing files are never overwritten.",
    )
    bundle.add_argument(
        "--logs",
        type=Path,
        default=None,
        help=(
            "Optional bounded JSONL log extract. Only keys timestamp/ts, level, event, "
            "component, code, check are accepted; free-form messages are rejected."
        ),
    )
    bundle.add_argument(
        "--json",
        action="store_true",
        help="Print bundle metadata and the versioned report as JSON.",
    )
    return parser


def _celery_ping(timeout: float) -> Any:
    """Bounded Celery liveness ping used by the knowledge check."""

    from app.celery_app import celery_app

    inspector = celery_app.control.inspect(timeout=max(0.5, min(float(timeout), 2.0)))
    return inspector.ping()


def _bundle_payload(artifact: BundleArtifact) -> dict:
    return {
        "path": str(artifact.path),
        "size_bytes": artifact.size_bytes,
        "generated_at": artifact.generated_at,
        "sections": list(artifact.sections),
        "format": artifact.manifest.get("bundle_format"),
        "format_version": artifact.manifest.get("format_version"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    redactor = SecretRedactor.from_settings(None)
    try:
        report = run_diagnostics(
            timeout=args.timeout,
            concurrency=args.concurrency,
            include_external=args.external,
            celery_ping=_celery_ping,
        )
        if args.command == "check":
            if args.json:
                print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
            else:
                print(report.to_text())
            return report.exit_code

        artifact = write_support_bundle(
            report,
            output_dir=args.output_dir,
            output=args.output,
            logs_path=args.logs,
        )
        if args.json:
            print(
                json.dumps(
                    {"bundle": _bundle_payload(artifact), "report": report.to_dict()},
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(report.to_text())
            print()
            print(f"Support bundle: {artifact.path}")
            print(f"Size:           {artifact.size_bytes} bytes")
            print(f"Sections:       {', '.join(artifact.sections)}")
            print(
                "Review the archive before sharing it outside your organization; "
                "redaction is best-effort."
            )
        return report.exit_code
    except BundleError as exc:
        print(f"support bundle error: {redactor.redact(str(exc))}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("diagnostics interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - never print a traceback with settings data
        print(
            f"diagnostics failed: {redactor.redact(f'{type(exc).__name__}: {exc}')}",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
