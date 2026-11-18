# OneOne Labs

Self-hosted, bring-your-own-key voice-agent software in development. Customers own their
cloud, AI and carrier accounts. The current implementation is the first foundation toward
7-day/30-day access passes; it is **not a certified or commercially released installation**.

The restored operator UI is preserved separately in commit `fc0f051`. Public signup remains
available at `/register`; every account creates a separate workspace.

## What works now

| Capability | Current evidence / limit |
| --- | --- |
| Workspace UI, signup, sessions, roles | API-backed; owner/admin/member/viewer. Signup user/workspace/session writes share one transaction. |
| BYOK provider connections | Settings → AI connections; encrypted keys, masked reads, account tests, rotation/revocation, audit records and agent assignment. Owners/admins manage connections. |
| Provider endpoint policy | Administrator host allowlist, HTTPS/443, no URL credentials/query/fragment, public DNS only, pinned destination IP and normal TLS hostname verification; redirects and environment proxies disabled. |
| Browser session access | Same-origin `/api/v1`; 60-second, one-use, session/transport/authentication-bound tickets in WebSocket subprotocols. Cookie/bearer, origin, workspace and current role checked before accept. One active browser socket per session. |
| Text execution | Compatible chat completion adapter with incremental SSE, tool calls, retrieval, guardrails, procedures, workflow and persisted transcripts. Provider failure returns an error. Output guardrails buffer text until validation. |
| Publication | Versions → Publish current draft creates an immutable release. Live sessions pin the published configuration; previews pin a draft snapshot. Existing sessions retain their configuration across edits/publications. |
| Scripted evaluations | Tests → draft/published targets use the shared session engine. Runs preserve release/configuration identity, transcripts and per-turn checks; business tools use fixtures. Text timing excludes speech; audio/telephony qualification remains pending. |
| Speech preview | Private CPU workers run Nova-3/Flux streaming and Pipecat transcription-to-runtime turns. Signed assignments, Redis capacity/leases, database generation fencing, interruption, drain and abandoned-session recovery are implemented. Two-worker deterministic container checks pass. Real English/Hindi quality, latency and ten-call capacity remain to be qualified. |
| Knowledge | Durable Celery ingestion jobs, private uploads, recovery/retries and UI job status; Unicode-aware lexical retrieval plus pinned local CPU `multilingual-e5-base` (768-d, MIT) or endpoint embeddings. Workspace-owned immutable index versions are built separately, activated atomically, pinned by releases/sessions/evaluations, and retained while referenced. Failed rebuilds keep the prior ready version; stale sources block new publications. Real English/Hindi retrieval with the pinned artifact passed. Container/PostgreSQL release qualification remains pending. |
| Tools and data | Tool schemas/execution history, encrypted auth/header secrets, idempotent legacy migration, exports and retention. Real human transfer remains unavailable. |
| Encrypted backup/restore | Versioned age-encrypted archive (`python -m app.backup`, Compose `backup` service) of the PostgreSQL dump, private storage tree and installation key; verified restore into a fresh database/storage target with credential and release-identity checks. Local only; AWS S3 delivery and cloud qualification pending. See [backup and restoration](docs/BACKUP_RESTORE.md). |
| Shared limits | Atomic Redis admission for authentication/public traffic/tickets; shared per-session turn locks. Production fails closed if Redis is missing. Local memory is development-only. |
| Portable deployment | Source-development Compose with Caddy, PostgreSQL/pgvector, restricted runtime DB role and Redis. API/DB/Redis have no published ports. Production images, installer and AWS qualification remain planned. |
| Telephony and campaigns | Workspace-owned Twilio accounts, signed callbacks, production Media Streams and shared browser/carrier voice capacity. Campaign start/resume/dial is durable: request/job/attempt rows, consent evidence, DNC/window/license rechecks, crash recovery, ambiguous-call reconciliation and a campaign worker/recovery loop. Recording lifecycle and real-carrier campaign qualification remain pending. |
| Licensing | Deployment-wide administrator allowlist; signed installation-bound 7/30-day passes with offline verification; runtime admission and expiry enforcement for new preview/API/public/inbound/outbound work, with active calls finishing and campaign pause/explicit-resume. Checkout, payments, receipts and the setup wizard remain pending. |
| AWS, S3 recordings/off-host backups | Not implemented. Encrypted local backups exist; S3 delivery and instance-role qualification do not. |

See [implementation status and release gates](docs/IMPLEMENTATION_STATUS.md),
[security and operator notes](docs/operations.md),
[encrypted backup and restoration](docs/BACKUP_RESTORE.md),
[usage costs](docs/USAGE_COSTS.md), and
[redistribution review](docs/legal/README.md).

## Local development

Requires Node.js 20+, Python 3.11+ and uv. Read `AGENTS.md` and the installed Next.js guides
before frontend changes.

```powershell
cd backend
uv sync
# Set these in backend/.env or the shell. Never commit populated environment files.
$env:ONEONE_DATABASE_URL='sqlite:///./oneone-dev.db'
$env:ONEONE_SECRET_KEY='<at-least-32-random-characters>'
$env:ONEONE_FRONTEND_URL='http://localhost:3000'
uv run uvicorn app.main:app --reload --port 8000
```

In another shell:

```powershell
npm ci
npm run dev
```

Open `http://localhost:3000/register`. Create an agent and open **Settings → AI connections**.
Create an LLM connection with its HTTPS API base (for example, the base ending in `/v1`),
exact model ID and your API key. Create a speech connection using `nova-3` and a Flux voice.
Assign both connections to the agent. Preview supports text and microphone modes.

Connection tests check `/models` for LLMs and `/v1/projects` for Deepgram. A Deepgram key
without project-list permission may fail that account test even if it can transcribe.
Neither test certifies model availability, streaming/tool behavior or voice quality.
Use only providers/models you have separately qualified. Preview sends customer content
to the assigned providers and incurs their ordinary usage charges.

Browser requests always use `/api/v1`. `ONEONE_API_URL` is server-only and controls server
fetches and the local development proxy; it is not a public build argument. In Compose,
Caddy routes API HTTP/WebSockets directly to the backend. Custom LLM hostnames require
`ONEONE_PROVIDER_ALLOWED_HOSTS` in the backend environment. Installation-wide LLM keys and
local Whisper/Flite speech are disabled by default; development opt-ins are
`ONEONE_ALLOW_INSTALLATION_LLM=true` and `ONEONE_ALLOW_LOCAL_AUDIO=true`.

## Compose development installation

```powershell
Copy-Item .env.example .env
# Set distinct database passwords and ONEONE_SECRET_KEY before running.
docker compose up -d --build
```

Only Caddy publishes ports (default `http://localhost:3000`). For a real domain, configure
`ONEONE_SITE_ADDRESS`, HTTP port 80, HTTPS port 443, the matching frontend origin and
secure cookies. This remains a developer/pilot deployment, not the planned signed-image
customer installer.

Fresh databases provision `oneone_app` without schema/role/database-creation rights. A
separate one-shot service applies migrations using the database owner; the API receives
only runtime credentials. Existing volumes require the documented role-provisioning
upgrade in [operations.md](docs/operations.md); initialization scripts do not rerun.

## Licensing

Pilot access is issued as a separate 7-day or 30-day pass, activated against
one installation, and verified locally from a signed Ed25519 entitlement. The
licensing service lives in `licensing/` and has its own database and signing
keyring; the customer API and verifier live in `backend/app/licensing/`.

```powershell
cd licensing
uv sync
uv run python -m license_service.cli keygen --kid lic-2026-01 --out-dir .license-keys
uv run alembic upgrade head
uv run uvicorn license_service.api:app --port 8100
```

Issue a pass with `uv run python -m license_service.cli issue-pass --days 7`.
Configure the customer installation with `ONEONE_LICENSE_SERVICE_URL` and
`ONEONE_LICENSE_PUBLIC_KEYS_FILE`, then `POST /api/v1/license/activate` as a
deployment administrator. Existing entitlements verify offline, so a
licensing-service outage does not block login or active calls. New AI sessions
and outbound dials require a valid local entitlement; at expiry new work stops
while admitted calls finish.

See [licensing](docs/LICENSING.md) for the signed format, key rotation,
activation/renewal semantics, clock policy, administrator boundary, recovery
and the runtime admission contract.

## Verification

```powershell
cd backend
uv run pytest -p no:cacheprovider
uv run ruff check app tests ../scripts
# Real-process licensing smoke test; uses both virtual environments.
uv run python ../scripts/license_smoke.py
cd ../licensing
uv run pytest
uv run ruff check .
cd ..
npm run typecheck
npm run build
```

Set `ONEONE_TEST_POSTGRES_URL` (for example
`postgresql+psycopg://user:password@127.0.0.1:5432/oneone_licensing`) to also run
the licensing-service PostgreSQL migration/concurrency checks and the
customer-database PostgreSQL upgrade/downgrade/upgrade check.

For independent build output, set `ONEONE_NEXT_DIST_DIR=.next-verification`. This avoids
touching a running developer build. See [verification instructions](docs/VERIFICATION.md)
for real PostgreSQL role tests, concurrent Redis tests and HTTP/WebSocket proxy smoke tests.

Deterministic speech tests do not prove spoken quality or certified concurrency. No real
AWS, carrier or paid-provider acceptance run is part of this foundation. The proposed
10-call installation target, p95 latency targets and English/Hindi qualification remain
release gates. No infrastructure or subscription purchases are authorized by this repository.
