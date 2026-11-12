"""Allow ``python -m license_service`` to run the CLI."""

from __future__ import annotations

from license_service.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
