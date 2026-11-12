"""``python -m app.backup`` entry point."""

from __future__ import annotations

import sys

from app.backup.cli import main

if __name__ == "__main__":
    sys.exit(main())
