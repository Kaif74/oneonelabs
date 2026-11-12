"""Administrative command line for the licensing service.

The CLI is the recommended pilot issuance path. It prints JSON to stdout and
logs to stderr; activation tokens are printed exactly once by ``issue-pass`` and
never appear in list/show output.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

from license_service.admin import installation_to_dict, pass_to_dict
from license_service.config import Settings, get_settings
from license_service.db import get_engine
from license_service.migrate import upgrade_database
from license_service.service import LicenseService, ServiceError
from license_service.signing import SigningConfigError, load_keyring, write_keypair_files
from license_service.timeutil import format_iso

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger("oneone.licensing.cli")


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _build_service(settings: Settings, *, need_keyring: bool) -> LicenseService:
    engine = get_engine(settings.database_url)
    keyring = None
    if need_keyring:
        keyring = load_keyring(settings.signing_keyring_file, settings.active_kid)
    return LicenseService(settings=settings, keyring=keyring, engine=engine)


def _cmd_init_db(_args: argparse.Namespace, settings: Settings) -> int:
    upgrade_database(settings.database_url)
    _print({"status": "ok", "database": settings.database_url})
    return 0


def _cmd_keygen(args: argparse.Namespace, _settings: Settings) -> int:
    private_path, public_path, public_b64 = write_keypair_files(
        args.kid, args.out_dir, force=args.force
    )
    _print(
        {
            "kid": args.kid,
            "private_keyring_file": str(private_path),
            "public_keys_file": str(public_path),
            "public_key": public_b64,
            "warning": "Keep the private keyring secret; publish only the public keys file.",
        }
    )
    return 0


def _cmd_issue_pass(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings, need_keyring=False)
    issued = service.issue_pass(
        args.days, note=args.note, release=args.release, issued_by=args.issued_by
    )
    print(
        json.dumps(
            {
                "pass_id": issued.pass_id,
                "token": issued.token,
                "days": issued.days,
                "release": issued.release,
                "issued_at": format_iso(issued.issued_at),
                "note": issued.note,
                "issued_by": issued.issued_by,
                "warning": "This activation token is shown once and is not stored in plaintext.",
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _cmd_list_passes(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings, need_keyring=False)
    rows = service.list_passes(status=args.status, limit=args.limit, offset=args.offset)
    _print([pass_to_dict(row) for row in rows])
    return 0


def _cmd_show_pass(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings, need_keyring=False)
    row = service.get_pass(args.pass_id)
    if row is None:
        raise ServiceError(404, "pass_not_found", "Pass was not found")
    entitlement = service.get_entitlement_for_pass(args.pass_id)
    payload = pass_to_dict(row)
    payload["signed_entitlement_present"] = bool(
        entitlement and entitlement.signed_entitlement
    )
    _print(payload)
    return 0


def _cmd_revoke_pass(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings, need_keyring=False)
    row = service.revoke_pass(args.pass_id, args.reason)
    _print(pass_to_dict(row))
    return 0


def _cmd_show_installation(args: argparse.Namespace, settings: Settings) -> int:
    service = _build_service(settings, need_keyring=False)
    row = service.get_installation(args.installation_id)
    if row is None:
        raise ServiceError(404, "installation_not_found", "Installation was not found")
    entitlement = (
        service.get_entitlement(row.current_entitlement_id)
        if row.current_entitlement_id
        else None
    )
    _print(installation_to_dict(row, entitlement))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="license_service", description="OneOne licensing service administration"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Apply licensing migrations")

    keygen = subparsers.add_parser("keygen", help="Generate an Ed25519 keypair")
    keygen.add_argument("--kid", required=True)
    keygen.add_argument("--out-dir", required=True)
    keygen.add_argument("--force", action="store_true")

    issue = subparsers.add_parser("issue-pass", help="Issue a 7 or 30 day pass")
    issue.add_argument("--days", type=int, choices=(7, 30), required=True)
    issue.add_argument("--note", default=None)
    issue.add_argument("--release", default=None)
    issue.add_argument("--issued-by", default=None)

    listing = subparsers.add_parser("list-passes", help="List passes")
    listing.add_argument("--status", choices=("issued", "activated", "revoked"), default=None)
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)

    show = subparsers.add_parser("show-pass", help="Show one pass")
    show.add_argument("pass_id")

    revoke = subparsers.add_parser("revoke-pass", help="Revoke a pass")
    revoke.add_argument("pass_id")
    revoke.add_argument("--reason", required=True)

    installation = subparsers.add_parser(
        "show-installation", help="Show installation binding state"
    )
    installation.add_argument("installation_id")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    handlers = {
        "init-db": _cmd_init_db,
        "keygen": _cmd_keygen,
        "issue-pass": _cmd_issue_pass,
        "list-passes": _cmd_list_passes,
        "show-pass": _cmd_show_pass,
        "revoke-pass": _cmd_revoke_pass,
        "show-installation": _cmd_show_installation,
    }
    try:
        return handlers[args.command](args, settings)
    except ServiceError as exc:
        print(json.dumps({"error": exc.code, "detail": exc.message}), file=sys.stderr)
        return 1
    except SigningConfigError as exc:
        print(json.dumps({"error": "signing_unavailable", "detail": str(exc)}), file=sys.stderr)
        return 1
    except FileExistsError as exc:
        print(json.dumps({"error": "already_exists", "detail": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
