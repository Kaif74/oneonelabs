"""Operator command for installation first-owner setup.

Run inside the backend container after migrations, with the installation's
normal environment (``ONEONE_DATABASE_URL`` and friends):

    python -m app.installation_cli issue-code --email owner@example.com
    python -m app.installation_cli status --email owner@example.com
    python -m app.installation_cli clear-administrator --confirm clear-installation-administrator

``issue-code`` prints the one-time code exactly once on stdout. Store it in the
operator's password manager or hand it directly to the intended account; do not
paste it into a URL, ticket, or log. Re-running ``issue-code`` invalidates the
outstanding code for that account. ``clear-administrator`` is the trusted-host
recovery path: it removes the durable binding and any outstanding setup codes so
a recovered account can claim a fresh code.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.core.db import get_engine
from app.installation_setup import (
    SetupError,
    clear_installation_administrator,
    get_installation_administrator,
    get_pending_setup_code,
    issue_setup_code,
)
from app.models import User

CLEAR_CONFIRMATION = "clear-installation-administrator"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.installation_cli",
        description="Manage one-time installation first-owner setup codes.",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    issue = subcommands.add_parser(
        "issue-code",
        help="Issue a one-time code, replacing any outstanding code for the account.",
    )
    issue.add_argument("--email", required=True, help="Existing account email")
    issue.add_argument(
        "--ttl-minutes",
        type=int,
        default=None,
        help="Code lifetime; defaults to ONEONE_INSTALLATION_SETUP_CODE_TTL_MINUTES.",
    )

    status = subcommands.add_parser(
        "status",
        help="Report whether an administrator is configured and whether a code is pending.",
    )
    status.add_argument("--email", required=True, help="Account email to inspect")

    clear = subcommands.add_parser(
        "clear-administrator",
        help=(
            "Unbind the administrator and invalidate outstanding setup codes "
            "for host-assisted recovery."
        ),
    )
    clear.add_argument(
        "--confirm",
        required=True,
        help=f"Type {CLEAR_CONFIRMATION} to proceed.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    engine = get_engine()
    try:
        with Session(engine) as session:
            if args.command == "issue-code":
                try:
                    token, record = issue_setup_code(
                        session,
                        email=args.email,
                        ttl_minutes=args.ttl_minutes,
                    )
                except SetupError as exc:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "code": exc.code,
                                "message": exc.message,
                            },
                            sort_keys=True,
                        )
                    )
                    return 1
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "setup_code": token,
                            "user_id": record.user_id,
                            "expires_at": _iso(record.expires_at),
                            "note": "This code is shown once. Reissuing invalidates it.",
                        },
                        sort_keys=True,
                    )
                )
                return 0

            if args.command == "clear-administrator":
                if args.confirm != CLEAR_CONFIRMATION:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "code": "confirmation_required",
                                "message": (
                                    "Re-run with --confirm "
                                    f"{CLEAR_CONFIRMATION} to unbind the administrator."
                                ),
                            },
                            sort_keys=True,
                        )
                    )
                    return 2
                removed, invalidated = clear_installation_administrator(session)
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "binding_removed": removed,
                            "codes_invalidated": invalidated,
                        },
                        sort_keys=True,
                    )
                )
                return 0

            user = session.exec(
                select(User).where(User.email == args.email.strip().lower())
            ).first()
            if user is None:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "code": "user_not_found",
                            "message": "No account exists with that email address.",
                        },
                        sort_keys=True,
                    )
                )
                return 1
            administrator = get_installation_administrator(session)
            pending = get_pending_setup_code(session, user.id)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "administrator_configured": administrator is not None,
                        "administrator_is_this_user": (
                            administrator is not None
                            and administrator.user_id == user.id
                        ),
                        "code_pending": pending is not None,
                        "code_expires_at": _iso(pending.expires_at)
                        if pending is not None
                        else None,
                    },
                    sort_keys=True,
                )
            )
            return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
