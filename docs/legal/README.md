# Redistribution inventory — development, not clearance

Run `backend/.venv/Scripts/python.exe scripts/inventory.py` from the repository root after
changing lockfiles. It reads `package-lock.json`, `backend/uv.lock`, installed package
manifests/wheel metadata, and installed license/notice files without network requests.

- `sbom.cdx.json`: CycloneDX 1.6 npm/Python lock inventory; includes optional/platform/dev
  entries. It is a dependency inventory, not the final shipped-container SBOM.
- `THIRD_PARTY_NOTICES.txt`: collected original notices for installed components.
- `inventory-review.json`: lockfile hashes and packages whose notices need collection/review.

The current inventory contains 260 components; 65 notices were uncollected, including
optional/platform packages absent from this Windows environment. Review the generated list
against exact Linux release contents. Do not equate an installed package's license label
with a legal conclusion. Release is blocked until required notices and artifact obligations
are resolved, the exact images are pinned/signed and container/OS SBOMs are generated.

| Component class | Obligation / remaining review |
| --- | --- |
| Next/React/Tailwind/Radix and transitive npm packages | Preserve installed license/attribution notices in the distribution; inspect `next` bundled/compiled third-party notices and Linux-only native packages in release images. |
| Python base/audio extras | Preserve wheel license/NOTICE files; distinguish base service dependencies from the optional Pipecat stack and its downloaded models/assets. |
| Geist font | Font is packaged through `geist`; retain its SIL Open Font License and font notices. Recheck font naming/modification obligations before distributing modified fonts. |
| CPU multilingual-e5-base | Pinned local CPU inference artifact `Xenova/multilingual-e5-base` revision `1ec9243030a27d1a115d5c340572074c125b58b2` (derived from `intfloat/multilingual-e5-base` revision `d128750597153bb5987e10b1c3493a34e5a4502a`, MIT). The model is downloaded/provisioned outside Git and is not bundled in the application image; preserve the model card, MIT license and tokenizer notices in distributions that ship the cache. Verify redistribution terms for the exact artifact files before release. |
| `onnxruntime` / `tokenizers` | Required Python inference dependencies. `onnxruntime` 1.31.1 and `tokenizers` 0.23.3 are in the lockfile/SBOM; `tokenizers` is Apache-2.0 and its wheel did not install a notice file, so collect and preserve the upstream license before redistribution. |
| Whisper/Flite/ffmpeg | Optional legacy local audio; model binaries are excluded by `.gitignore` and not downloaded here. ffmpeg obligations depend on the actual build/configuration/codecs; voices and model assets need separate attribution review. No blanket binary-redistribution clearance. |
| `node:22-alpine`, `python:3.12-slim`, uv image | Record digest, architecture, OS/runtime component licenses, available sources and notices for the actual release layers; current mutable build tags are development-only. |
| `pgvector/pgvector:pg16` | Review PostgreSQL/pgvector and OS notices/source obligations for exact layers; currently a development image reference. |
| `redis:7-alpine` | Review the exact Redis version and its applicable licensing (Redis licensing varies by release); do not assume a floating tag has historical BSD terms. Retain required license notices and resolve distribution terms before commercial packaging. |
| `caddy:2-alpine` | Collect Caddy, Go module and OS notices/SBOM from the exact image; review any added modules separately. |
| Deepgram, LLM and carrier APIs | No provider model binaries are redistributed by the BYOK path. API/service terms, account use, data-processing and customer contracting still need review. |
| LocalStack | Development/test-only emulator; never part of customer production Compose. Actual Student license eligibility, project-use terms and service entitlements remain unverified. |

The SBOM currently does not enumerate container OS layers, bundled compiled dependencies
inside upstream packages, font sub-assets or models downloaded outside the lockfiles.
Generate vendor/container inventories in Linux release CI and reconcile them before shipping.
