"""Provision the pinned CPU embedding artifact into a local model cache.

This is an operator tool, not part of request handling. It downloads only the
hard-coded Xenova/multilingual-e5-base revision, verifies every file against a
recorded SHA-256 digest, and writes a manifest for audit. Re-running is
idempotent; use ``--force`` to replace corrupt files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ARTIFACT = "Xenova/multilingual-e5-base"
ARTIFACT_REVISION = "1ec9243030a27d1a115d5c340572074c125b58b2"
BASE_URL = f"https://huggingface.co/{ARTIFACT}/resolve/{ARTIFACT_REVISION}"
USER_AGENT = "oneone-model-provision/1"


@dataclass(frozen=True)
class ArtifactFile:
    remote: str
    local: str
    size: int
    sha256: str
    timeout: int = 120


FILES = (
    ArtifactFile(
        "config.json",
        "config.json",
        686,
        "4c27930e59106027abab56f7531c1fa6b14bbf31e8229ec36d68affa4e869bcd",
    ),
    ArtifactFile(
        "tokenizer.json",
        "tokenizer.json",
        17_082_660,
        "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
    ),
    ArtifactFile(
        "tokenizer_config.json",
        "tokenizer_config.json",
        418,
        "efb5c0d09722e5fe59a462cd2a9976ee216d55b037597d997cd3fe833216da15",
    ),
    ArtifactFile(
        "special_tokens_map.json",
        "special_tokens_map.json",
        280,
        "06e405a36dfe4b9604f484f6a1e619af1a7f7d09e34a8555eb0b77b66318067f",
    ),
    ArtifactFile(
        "sentencepiece.bpe.model",
        "sentencepiece.bpe.model",
        5_069_051,
        "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
    ),
    ArtifactFile(
        "onnx/model_quantized.onnx",
        "model_quantized.onnx",
        278_647_662,
        "df7a9a29309e3ad491e1783adf8baee710262cc06079c7cbab63c630277fac94",
        timeout=1800,
    ),
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verified(path: Path, artifact: ArtifactFile) -> bool:
    return (
        path.is_file()
        and path.stat().st_size == artifact.size
        and sha256(path) == artifact.sha256
    )


def download(artifact: ArtifactFile, destination: Path) -> None:
    url = f"{BASE_URL}/{artifact.remote}"
    print(f"Downloading {artifact.local} from {url}", file=sys.stderr)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=destination.parent, prefix=f".{destination.name}.", suffix=".part", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            with urllib.request.urlopen(request, timeout=artifact.timeout) as response:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    handle.write(block)
        except Exception:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    if temporary.stat().st_size != artifact.size or sha256(temporary) != artifact.sha256:
        size = temporary.stat().st_size
        digest = sha256(temporary)
        temporary.unlink(missing_ok=True)
        raise RuntimeError(
            f"{artifact.local} failed verification: size={size} expected={artifact.size} "
            f"sha256={digest} expected={artifact.sha256}"
        )
    os.replace(temporary, destination)


def provision(output: Path, *, force: bool = False) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    records = []
    for artifact in FILES:
        destination = output / artifact.local
        present = verified(destination, artifact)
        if force or not present:
            try:
                download(artifact, destination)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise RuntimeError(
                    f"Could not download {artifact.local}: {exc}. Provision the cache "
                    "on a connected host and copy it to the deployment volume."
                ) from exc
        records.append(
            {
                "path": artifact.local,
                "size": artifact.size,
                "sha256": artifact.sha256,
                "downloaded": not present,
            }
        )
    manifest = {
        "artifact": ARTIFACT,
        "artifact_revision": ARTIFACT_REVISION,
        "upstream_model": "intfloat/multilingual-e5-base",
        "upstream_revision": "d128750597153bb5987e10b1c3493a34e5a4502a",
        "license": "MIT",
        "dimensions": 768,
        "query_prefix": "query",
        "passage_prefix": "passage",
        "pooling": "mean",
        "normalize": True,
        "files": records,
    }
    (output / "oneone-model-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default=os.environ.get(
            "ONEONE_EMBEDDING_LOCAL_MODEL_PATH", "models/multilingual-e5-base"
        ),
        help="Model cache directory (default: ONEONE_EMBEDDING_LOCAL_MODEL_PATH)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and replace files even when checksums match",
    )
    args = parser.parse_args()
    try:
        manifest = provision(Path(args.output).expanduser(), force=args.force)
    except RuntimeError as exc:
        print(f"Model provisioning failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
