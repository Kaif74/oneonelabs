"""Build a lockfile software inventory and collect installed license notices, offline.

Run with the backend venv Python so Python wheel metadata is available. Does not assert
legal clearance or include OS packages inside container base images.
"""

import hashlib
import importlib.metadata
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "legal"
OUTPUT.mkdir(parents=True, exist_ok=True)
components = {}
notices = []
missing = []


def license_texts(directory):
    if not directory.is_dir():
        return []
    return sorted(
        p
        for p in directory.iterdir()
        if p.is_file()
        and p.name.lower().split(".")[0] in {"license", "licence", "copying", "notice"}
    )


def add(name, version, ecosystem, license_name, files, scope="required"):
    ref = f"pkg:{ecosystem}/{quote(name, safe='/@')}@{version}"
    component = {
        "type": "library",
        "bom-ref": ref,
        "name": name,
        "version": version,
        "purl": ref,
        "scope": scope,
    }
    if license_name:
        component["licenses"] = [{"license": {"name": license_name}}]
    components[ref] = component
    collected = []
    for path in files:
        if path.is_file():
            collected.append(path.read_text(encoding="utf-8", errors="replace"))
    if collected:
        notices.append(
            f"\n{'=' * 72}\n{name} {version} ({ecosystem})\n\n" + "\n\n".join(collected)
        )
    else:
        missing.append(
            {
                "name": name,
                "version": version,
                "ecosystem": ecosystem,
                "reason": "License notice not installed or missing; review before redistribution",
            }
        )


npm = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))
for location, package in npm["packages"].items():
    if not location or not package.get("version"):
        continue
    name = package.get("name") or location.rsplit("node_modules/", 1)[-1]
    directory = ROOT / location
    license_name = package.get("license", "")
    manifest = directory / "package.json"
    if manifest.is_file():
        license_name = json.loads(manifest.read_text(encoding="utf-8")).get(
            "license", license_name
        )
    add(
        name,
        package["version"],
        "npm",
        str(license_name or ""),
        license_texts(directory),
        "optional" if package.get("optional") or package.get("dev") else "required",
    )

locked = tomllib.loads((ROOT / "backend" / "uv.lock").read_text(encoding="utf-8"))
for package in locked["package"]:
    if package["name"] == "oneone-backend":
        continue
    name = package["name"]
    version = package.get("version", "")
    if not version:
        continue
    files = []
    license_name = ""
    scope = "optional"
    try:
        distribution = importlib.metadata.distribution(name)
        if distribution.version == version:
            scope = "required"
            license_name = (
                distribution.metadata.get("License-Expression")
                or distribution.metadata.get("License")
                or ""
            )
            for file in distribution.files or []:
                if re.search(
                    r"(^|/)(licenses?/|copying|notice|licen[sc]e)", str(file), re.IGNORECASE
                ):
                    path = Path(distribution.locate_file(file))
                    if path.is_file():
                        files.append(path)
    except importlib.metadata.PackageNotFoundError:
        pass
    add(name, version, "pypi", license_name, files, scope)

bom = {
    "bomFormat": "CycloneDX",
    "specVersion": "1.6",
    "version": 1,
    "metadata": {
        "component": {"type": "application", "name": "OneOne Labs", "version": "0.1.0"},
        "properties": [
            {
                "name": "oneone:scope",
                "value": (
                    "Locked npm/Python dependencies; OS/container/model inventory "
                    "requires release review"
                ),
            }
        ],
    },
    "components": sorted(components.values(), key=lambda row: row["bom-ref"]),
}
(OUTPUT / "sbom.cdx.json").write_text(
    json.dumps(bom, indent=2) + "\n", encoding="utf-8"
)
notice_text = "\n".join(line.rstrip() for line in "\n".join(notices).splitlines()) + "\n"
(OUTPUT / "THIRD_PARTY_NOTICES.txt").write_text(
    "OneOne Labs third-party notices collected from installed packages.\n"
    "See inventory-review.json for uncollected notices. "
    "Container and model obligations remain separate.\n"
    + notice_text,
    encoding="utf-8",
)
review = {
    "lockfile_sha256": {
        str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (ROOT / "package-lock.json", ROOT / "backend" / "uv.lock")
    },
    "components": len(components),
    "uncollected_notices": missing,
}
(OUTPUT / "inventory-review.json").write_text(
    json.dumps(review, indent=2) + "\n", encoding="utf-8"
)
print(
    f"Inventoried {len(components)} locked components; {len(missing)} notices need release review"
)
