"""Command-line interface for encrypted OneOne installation backups.

Secrets are accepted only through protected inputs:

* recovery passphrase: ``--passphrase-file`` or an interactive terminal prompt;
* database URL: ``ONEONE_DATABASE_URL`` or ``--database-url-file``;
* application encryption key: the ``ONEONE_SECRET_KEY`` environment variable.

No command accepts a passphrase, database password, provider key or application
key as a visible argument.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from app.backup.constants import BACKUP_FORMAT_VERSION, TOOL_NAME, TOOL_VERSION
from app.backup.errors import (
    AuthenticationError,
    BackupError,
    CompatibilityError,
    IntegrityError,
    RestoreError,
)
from app.backup.service import (
    CreateOptions,
    RestoreOptions,
    create_backup,
    inspect_archive,
    preflight,
    prune_backups,
    restore_archive,
    verify_archive,
)

logger = logging.getLogger("oneone.backup")

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_INTEGRITY = 4
EXIT_RESTORE = 5
EXIT_NOT_READY = 6
EXIT_FAILED = 1


def _path(value: str) -> Path:
    return Path(value).expanduser()


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the safe result summary as JSON on stdout.",
    )


def _add_passphrase(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--passphrase-file",
        type=_path,
        help=(
            "Protected file containing the recovery passphrase on its first line. "
            "Without this option the passphrase is prompted for on a terminal."
        ),
    )


def _add_database(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--database-url-file",
        type=_path,
        help=(
            "Protected file containing the PostgreSQL URL on its first line. "
            "Defaults to ONEONE_DATABASE_URL. URLs are never accepted as arguments."
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.backup",
        description=(
            "Create, verify, inspect, restore and prune encrypted OneOne installation "
            "backups. See docs/BACKUP_RESTORE.md for the operator procedure."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{TOOL_NAME} {TOOL_VERSION} (format {BACKUP_FORMAT_VERSION})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the safe result summary as JSON on stdout.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create", help="Capture and encrypt a backup")
    create.add_argument(
        "--backup-dir",
        type=_path,
        default=None,
        help="Directory for generated archives (default: ONEONE_BACKUP_DIR or ./backups).",
    )
    create.add_argument(
        "--output",
        type=_path,
        default=None,
        help="Explicit archive path. Must not already exist; spaces and Unicode are allowed.",
    )
    create.add_argument("--label", default="", help="Optional non-secret operator label")
    create.add_argument(
        "--retain",
        type=int,
        default=None,
        help="Keep this many tool-owned backups after success (0 disables).",
    )
    create.add_argument(
        "--allow-in-flight",
        action="store_true",
        help=(
            "Capture even when active runtime sessions or queued/running knowledge jobs "
            "remain. Restoration will quarantine them instead of replaying work."
        ),
    )
    create.add_argument(
        "--wait-idle",
        type=int,
        default=0,
        metavar="SECONDS",
        help="Wait up to this long for runtime sessions and knowledge jobs to settle.",
    )
    create.add_argument(
        "--storage-dir",
        type=_path,
        default=None,
        help="Application storage root (default: ONEONE_KNOWLEDGE_STORAGE_DIR).",
    )
    create.add_argument(
        "--pg-dump",
        default=None,
        help="Path to pg_dump (default: ONEONE_PG_DUMP or PATH).",
    )
    _add_passphrase(create)
    _add_database(create)

    inspect = subparsers.add_parser(
        "inspect", help="Read authenticated manifest metadata without applying data"
    )
    inspect.add_argument("archive", type=_path)
    inspect.add_argument(
        "--public",
        action="store_true",
        help="Only read the non-secret outer header; do not prompt for a passphrase.",
    )
    _add_passphrase(inspect)

    verify = subparsers.add_parser(
        "verify", help="Authenticate and hash-check the complete archive"
    )
    verify.add_argument("archive", type=_path)
    verify.add_argument(
        "--deep",
        action="store_true",
        help="Also validate the embedded PostgreSQL custom-format dump table of contents.",
    )
    _add_passphrase(verify)

    restore = subparsers.add_parser(
        "restore", help="Restore into a freshly created database and storage directory"
    )
    restore.add_argument("archive", type=_path)
    restore.add_argument(
        "--storage-dir",
        type=_path,
        required=True,
        help="Empty target storage directory (use a new Compose project volume).",
    )
    restore.add_argument(
        "--secret-key-out",
        type=_path,
        required=True,
        help="Write the restored application encryption key here with mode 0600.",
    )
    restore.add_argument(
        "--upgrade-schema",
        action="store_true",
        help="Allow restoring an older known migration revision, then run alembic upgrade head.",
    )
    restore.add_argument(
        "--runtime-role",
        default=None,
        help="Optionally grant runtime-role access after restore (for example oneone_app).",
    )
    restore.add_argument(
        "--allow-credential-check-failures",
        action="store_true",
        help="Do not fail the restore when a stored credential cannot be decrypted.",
    )
    restore.add_argument(
        "--expected-installation-id",
        default=None,
        help=(
            "Assert the deployment identity this target should run (inst_<32 hex>). A "
            "mismatch with the archive fails unless --allow-identity-change is given."
        ),
    )
    restore.add_argument(
        "--allow-identity-change",
        action="store_true",
        help=(
            "Restore an archive from a different installation as a replacement: adopt "
            "--expected-installation-id and clear the old entitlement pointer."
        ),
    )
    restore.add_argument(
        "--pg-restore",
        default=None,
        help="Path to pg_restore (default: ONEONE_PG_RESTORE or PATH).",
    )
    _add_passphrase(restore)
    _add_database(restore)

    preflight = subparsers.add_parser(
        "preflight", help="Report migration revision, write activity and disk readiness"
    )
    preflight.add_argument(
        "--backup-dir",
        type=_path,
        default=None,
        help="Directory that will receive backups.",
    )
    preflight.add_argument(
        "--storage-dir",
        type=_path,
        default=None,
        help="Application storage root.",
    )
    preflight.add_argument("--wait-idle", type=int, default=0, metavar="SECONDS")
    preflight.add_argument("--allow-in-flight", action="store_true")
    _add_database(preflight)

    prune = subparsers.add_parser(
        "prune", help="Remove older backups created by this tooling only"
    )
    prune.add_argument("--backup-dir", type=_path, default=None)
    prune.add_argument(
        "--keep",
        type=int,
        required=True,
        help="Number of newest tool-owned backups to keep (0 removes all tool-owned archives).",
    )
    for subparser in (create, inspect, verify, restore, preflight, prune):
        _add_json(subparser)
    return parser


def _print_result(result: dict | None, as_json: bool) -> None:
    if result is None:
        return
    if as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
        return
    for key, value in result.items():
        if key in {"deleted", "kept", "skipped"} and isinstance(value, list):
            print(f"{key}: {len(value)}")
            for item in value:
                print(f"  {item}")
        elif isinstance(value, dict):
            print(f"{key}:")
            for nested_key, nested_value in value.items():
                print(f"  {nested_key}: {nested_value}")
        else:
            print(f"{key}: {value}")


def _backup_dir(value: Path | None) -> Path:
    if value is not None:
        return value
    import os

    return Path(os.environ.get("ONEONE_BACKUP_DIR", "backups")).expanduser()


def _storage_dir(value: Path | None) -> Path:
    if value is not None:
        return value
    from app.core.config import get_settings

    return Path(get_settings().knowledge_storage_dir).expanduser()


def _retain(value: int | None) -> int:
    if value is not None:
        return value
    import os

    raw = os.environ.get("ONEONE_BACKUP_RETENTION", "7")
    try:
        return int(raw)
    except ValueError as exc:
        raise CompatibilityError("ONEONE_BACKUP_RETENTION must be an integer") from exc


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    try:
        if args.command == "create":
            result = create_backup(
                CreateOptions(
                    backup_dir=_backup_dir(args.backup_dir),
                    database_url_file=args.database_url_file,
                    storage_dir=_storage_dir(args.storage_dir),
                    output=args.output,
                    label=args.label,
                    allow_in_flight=args.allow_in_flight,
                    wait_idle_seconds=args.wait_idle,
                    retain=_retain(args.retain),
                    pg_dump=args.pg_dump,
                    passphrase_file=args.passphrase_file,
                )
            )
        elif args.command == "inspect":
            result = inspect_archive(
                archive=args.archive,
                passphrase_file=args.passphrase_file,
                public_only=args.public,
            )
        elif args.command == "verify":
            result = verify_archive(
                archive=args.archive,
                passphrase_file=args.passphrase_file,
                deep=args.deep,
            )
        elif args.command == "restore":
            result = restore_archive(
                RestoreOptions(
                    archive=args.archive,
                    database_url_file=args.database_url_file,
                    storage_dir=args.storage_dir,
                    secret_key_out=args.secret_key_out,
                    passphrase_file=args.passphrase_file,
                    upgrade_schema=args.upgrade_schema,
                    runtime_role=args.runtime_role,
                    allow_credential_check_failures=args.allow_credential_check_failures,
                    pg_restore=args.pg_restore,
                    expected_installation_id=args.expected_installation_id,
                    allow_identity_change=args.allow_identity_change,
                )
            )
        elif args.command == "preflight":
            result = preflight(
                backup_dir=_backup_dir(args.backup_dir),
                storage_dir=_storage_dir(args.storage_dir),
                database_url_file=args.database_url_file,
                wait_idle_seconds=args.wait_idle,
                allow_in_flight=args.allow_in_flight,
            )
        elif args.command == "prune":
            result = prune_backups(
                backup_dir=_backup_dir(args.backup_dir),
                keep=args.keep,
            )
        else:  # pragma: no cover - argparse enforces the command set
            parser.error("unknown command")
            return EXIT_USAGE
    except AuthenticationError as exc:
        logger.error("%s", exc)
        return EXIT_AUTH
    except IntegrityError as exc:
        logger.error("%s", exc)
        return EXIT_INTEGRITY
    except RestoreError as exc:
        logger.error("%s", exc)
        return EXIT_RESTORE
    except CompatibilityError as exc:
        logger.error("%s", exc)
        return EXIT_USAGE
    except BackupError as exc:
        logger.error("%s", exc)
        return EXIT_FAILED
    except KeyboardInterrupt:
        logger.error("Interrupted; no complete archive or restored installation was committed")
        return EXIT_FAILED
    _print_result(result, args.json)
    if args.command == "preflight" and isinstance(result, dict) and not result.get("ready"):
        logger.error(
            "Preflight reports in-flight or dispatch-capable work; stop writers or pass "
            "--allow-in-flight before capturing"
        )
        return EXIT_NOT_READY
    return EXIT_OK
