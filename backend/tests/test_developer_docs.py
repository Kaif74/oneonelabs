"""Documentation link checks for the Developer API hub."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"
LINK = re.compile(r"\]\(([^)]+)\)")

DOC_FILES = ["DEVELOPER_API.md", "DEVELOPER_API_COVERAGE.md"]


def _targets(text: str) -> list[str]:
    found = []
    for match in LINK.finditer(text):
        target = match.group(1).strip()
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        found.append(target.split("#", 1)[0])
    return found


def test_developer_docs_exist_and_links_resolve() -> None:
    for name in DOC_FILES:
        path = DOCS / name
        assert path.exists(), f"missing {name}"
        for target in _targets(path.read_text(encoding="utf-8")):
            if not target:
                continue
            assert (DOCS / target).resolve().exists(), f"{name}: broken link {target}"


def test_installed_hub_and_discovery_files_exist() -> None:
    assert (REPO_ROOT / "src" / "app" / "(workspace)" / "developers" / "page.tsx").exists()
    assert (REPO_ROOT / "src" / "app" / "llms.txt" / "route.ts").exists()
    assert (REPO_ROOT / "backend" / "app" / "api" / "routes" / "developers.py").exists()
