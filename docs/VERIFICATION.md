# Verification workflow

From the repository root, run frontend types/build and the backend deterministic suite.
Use a separate Next output directory when a developer server owns `.next`:

```powershell
npm run typecheck
$env:ONEONE_NEXT_DIST_DIR='.next-verification'
npm run build
cd backend
uv run pytest -p no:cacheprovider
uv run ruff check app tests ../scripts
```

Workflow transition checks and the SQLite migration round trip:

```powershell
cd backend
uv run pytest tests/test_workflow_transitions.py -p no:cacheprovider
$env:ONEONE_DATABASE_URL='sqlite:///./workflow-migration-verification.db'
uv run alembic upgrade head
uv run alembic downgrade b9d4f6a7c8e1
uv run alembic upgrade head
Remove-Item workflow-migration-verification.db
```

The focused suite covers step completion, tool success/failure/missing calls/invalid
arguments, branch priority and fallback, bounded cycles, guardrail and provider-error
preservation, cancellation, legacy pinning, empty workflows and validation. It uses
deterministic provider/tool adapters and does not exercise speech or carrier paths. The
PostgreSQL workflow persistence regression runs with the opt-in commands below and is
skipped when `ONEONE_TEST_DATABASE_URL` is unset. This repository has no frontend lint
script or ESLint dependency; run typecheck/build and do not report lint as passed.

## PostgreSQL and Redis

The verification Compose project uses disposable PostgreSQL tmpfs and localhost-only test
ports 55432/56379. Credentials in that file are public test fixtures and must never be used
for a customer installation. It has no cloud dependencies.

```powershell
docker compose -f docker-compose.test.yml up -d --wait
cd backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_migration:local-verification-only@127.0.0.1:55432/oneone_test'
uv run alembic upgrade head
cd ..
Get-Content backend/tests/provision_test_role.sql | docker compose -f docker-compose.test.yml exec -T db psql -U oneone_migration -d oneone_test -v ON_ERROR_STOP=1
cd backend
$env:ONEONE_TEST_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:55432/oneone_test'
$env:ONEONE_TEST_REDIS_URL='redis://127.0.0.1:56379/0'
uv run pytest tests/test_postgres_isolation.py tests/test_shared_limits.py -p no:cacheprovider
```

Provision the test role after migrations finish; the provisioning script can be rerun
to restore grants after rebuilding the disposable database. The test asserts the database name,
runtime role, lack of superuser/schema rights, tenant joins/aliases, cross-tenant writes
and concurrent Redis admission. Default deterministic runs skip external-service tests
unless those explicit URLs are supplied. Repeat schema downgrade/upgrade only against
this disposable test database, never a customer database.

For wire-level proxy checks, run a verification backend on 8100 using that restricted
database role, `ONEONE_AUTO_CREATE_TABLES=false`, a disposable `ONEONE_SECRET_KEY`,
`ONEONE_LICENSE_DEV_MODE=true` (the disposable installation has no signed entitlement),
`ONEONE_FRONTEND_URL=http://127.0.0.1:3101` and the test Redis. In another shell start
Next dev with `ONEONE_API_URL=http://127.0.0.1:8100/api/v1`,
`ONEONE_NEXT_DIST_DIR=.next-verification` and `--hostname 127.0.0.1 --port 3101`. Then run:

```powershell
backend/.venv/Scripts/python.exe scripts/smoke_same_origin.py
```

This creates a disposable local QA workspace, verifies an HttpOnly session cookie,
agent creation, private-endpoint rejection and a ticket-authenticated WebSocket
ready/ping/end exchange through the real Next proxy. It does not call any external AI
provider. Stop verification servers and use `docker compose -f docker-compose.test.yml down`
after testing. PostgreSQL tmpfs contents are disposable.

## Knowledge ingestion jobs

`backend/tests/test_knowledge_jobs.py` drives the durable lifecycle without Redis or a live
Celery worker: it claims a queued job, simulates repeated and concurrent delivery, expires a
lease to exercise recovery, injects broker publication failure, exhausts retries, checks
permanent input failures, rejects stale document revisions after edit/delete/reindex races,
verifies a failed rebuild preserves the prior chunks/count/status, rejects embedding dimension
mismatches and checks retained-source cleanup. `backend/tests/test_knowledge.py` covers the
workspace-scoped async API, job list/detail/retry, cross-workspace rejection, private upload
storage and English/Hindi retrieval. The PostgreSQL run above adds restricted-role job scoping
and claiming. `backend/tests/test_knowledge_indexes.py` covers immutable workspace index
versions, atomic activation, stale-source rejection, failed-rebuild retention, embedding
identity mismatches, release/preview pinning, retention and workspace isolation. The new
`backend/tests/test_knowledge_version_pinning.py` adds version-pinning, legacy schema-1
snapshot and embedding-identity enforcement checks.

These pytest cases are deterministic component tests. For a real Linux worker check,
use the disposable PostgreSQL/Redis services above, then run from the repository root:

```powershell
docker build -t oneone-knowledge-review:local backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:55432/oneone_test'
$env:ONEONE_REDIS_URL='redis://127.0.0.1:56379/0'
backend/.venv/Scripts/python.exe scripts/smoke_knowledge_worker.py
```

The script refuses other database/Redis targets, starts its own Linux worker container,
tests a persisted private Unicode upload and duplicate delivery, kills the worker during
a controlled local HTTP fetch, expires the lease, runs recovery and verifies completion
after restart. It deletes its own container/workspace and uses no AI provider. The test
explicitly permits its private local HTTP source; this is not a production endpoint-policy
setting or a full Compose/installation acceptance test.

For a reproducible real-model check, provision the pinned cache as described in
`operations.md`, then run from the repository root:

```powershell
backend/.venv/Scripts/python.exe scripts/check_local_embeddings.py
```

The script uses a disposable SQLite database and makes no network or model-download calls.
It loads the local CPU artifact with checksum verification, drives four English/Hindi
documents through the real document and version jobs, asserts 4/4 top-1 retrieval, and
reports load time, RSS and per-query latency. It exits non-zero on any failure. Compose
deployments provision the same cache with
`docker compose --profile embeddings run --rm model-provisioner`.

For an API-level manual restart check, submit an upload or reindex with the worker
stopped, confirm the document/job remains `queued`, start `knowledge-worker`, and confirm one
completed job with one installed index. Stop Redis during submission to confirm the API still
returns the accepted job and the recovery loop publishes it after Redis returns. Never run
these checks against customer data or a customer database.

## Runtime license admission

`tests/test_licensing.py` covers the shared evaluator, administration boundary and the
runtime admission contract: missing/expired/malformed/wrong-installation/release-ineligible
entitlements, clock anomaly, licensing-service outage, retries that cannot create an
admitted session, reconnect tickets for an existing session, active-session continuity after
expiry, gated evaluations and public channels, and post-expiry management. `tests/
test_campaigns.py`, `test_telephony.py`, `test_call_control.py` and `test_diagnostics.py`
cover campaign pause/explicit resume, individual dial rechecks, inbound fallback and
`LICENSE-001`. Deterministic tests use `ONEONE_LICENSE_DEV_MODE=true` as the explicit
development fallback; enforcement tests disable it and install signed entitlements with the
test key.

```powershell
cd backend
uv run pytest tests/test_licensing.py tests/test_campaigns.py tests/test_telephony.py `
  tests/test_call_control.py tests/test_diagnostics.py tests/test_license_migration.py -p no:cacheprovider
```

Harnesses that create sessions through the API must set `ONEONE_LICENSE_DEV_MODE=true`
(they are disposable development installations). `scripts/smoke_voice_workers.py` sets it
for its containers; for `scripts/smoke_same_origin.py`, add it to the verification backend
environment.

## First-owner installation setup

`tests/test_installation_setup.py` covers the one-time code lifecycle and the
administrator boundary: wrong-account, missing-session, and API-key rejection; expired,
replayed, and reissued codes; workspace ownership and switching; transaction rollback when
the administrator insert conflicts; a fresh public signup that confers no production
administrator; the legacy allowlist still authorizing; and a claim that then authorizes a
real license activation. `tests/test_installation_setup_migration.py` round-trips the
migrations on SQLite and PostgreSQL, including the unique pending-code index.

Concurrent issuance and claim tests run on SQLite by default. CI creates a separate
`oneone_setup_test` PostgreSQL database and runs the migration round trip before
provisioning the restricted runtime role. To reproduce locally, create an empty
`oneone_setup_test` database in the disposable PostgreSQL service and run:

```powershell
cd backend
$env:ONEONE_TEST_INSTALLATION_MIGRATION_URL='postgresql+psycopg://oneone_migration:local-verification-only@127.0.0.1:55432/oneone_setup_test'
uv run pytest tests/test_installation_setup_migration.py -k postgres -p no:cacheprovider
Get-Content tests/provision_test_role.sql -Raw | docker compose -f ../docker-compose.test.yml exec -T db psql -U oneone_migration -d oneone_setup_test -v ON_ERROR_STOP=1
$env:ONEONE_TEST_INSTALLATION_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:55432/oneone_setup_test'
uv run pytest tests/test_installation_setup.py -k postgres -p no:cacheprovider
```

The harness verifies the database and restricted role, then removes only rows created by
the test. Reissue a code with `python -m app.installation_cli issue-code --email <address>`
inside the backend container after migrations; the plaintext code is printed once and is
never written to the database or a log.

## Dedicated voice workers

Install the locked audio extra for worker tests with `uv sync --frozen --extra audio`
inside `backend`. `tests/test_voice_workers.py` covers protocol construction/framing,
assignment signatures/replay, ownership loss, fenced commits, HTTP ownership enforcement,
disconnect cleanup, backpressure, lease recovery, readiness, draining and Pipecat runtime
execution. Restricted-role PostgreSQL tests reject stale transcript writes, and Redis
tests exercise concurrent pool/workspace/installation limits and generation-safe release.

With the disposable services migrated and provisioned as described above, run the
multi-process harness from the repository root.

```powershell
docker build --load --build-arg INSTALL_AUDIO=true -t oneone-voice-review:local backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:55432/oneone_test'
$env:ONEONE_REDIS_URL='redis://127.0.0.1:56379/0'
backend/.venv/Scripts/python.exe scripts/smoke_voice_workers.py
```

The harness starts an actual gateway and two Linux voice workers, mounting the
database-restricted `tests/voice_worker_fixture.py` provider adapters. It exercises
signup, BYOK binding, ingestion, publication, ticket-authenticated PCM, a real local
HTTP tool, retrieval, workflow completion, interruption, capacity rejection, SIGTERM
draining and killing a worker during a turn. It verifies persisted results and cleans
up its own containers and workspace. It refuses any database except `oneone_test`
under `oneone_app` and uses the local test Redis. Fake provider keys are intentional.

On the documented Docker/WSL2 Linux environment (2026-11-15) the knowledge-worker and
two-worker voice harnesses both pass. Enabling them exposed a PostgreSQL-only
insert-order failure in index-job creation, fixed by flushing the version before the
job, and three harness gaps: index rows were not cleaned up after a successful run,
the voice fixture never built/activated its ingested index before publishing, and
readiness checked worker registration but not free capacity. The readiness gate now
requires both workers to report free capacity, removing a startup race.

The fixture emits simulated transcriptions and audio and measures one deterministic
conversation at a time across two open audio sessions. The printed timings and sampled
container resource usage describe that local run. English/Hindi voice quality, production
latency, ten concurrent calls and a two-hour soak remain acceptance work.

## Carrier media (Twilio)

`tests/test_carrier_media.py` exercises the production Media Streams path with synthetic
state and deterministic speech adapters: token issue/verification/tamper/expiry/single
use, target-binding rejection (account, call SID, workspace, number, session, release,
generation), terminal calls, missing admission evidence, expired deadlines, cross-workspace
and replay rejection, TwiML and μ-law/PCM16 codec, websocket audio in/out with `mark` and
interruption `clear`, bounded DTMF, silence, transfer success/failure, relay failure
cleanup, pinned-release conversation execution with knowledge/tool/workflow and persisted
call/conversation linkage, license expiry between setup and media, outbound session
binding/default media URL, shared browser/carrier capacity, and diagnostics configuration.

Run it with the normal backend environment:

```powershell
cd backend
.venv/Scripts/python.exe -m pytest tests/test_carrier_media.py -p no:cacheprovider
```

Real Twilio qualification is separate and requires a capped budget, live credentials and a
publicly reachable stream URL. Before running it, verify the manual checklist:
inbound support call audio in both directions; individual outbound call audio; barge-in
while the agent speaks (queued playback stops and no stale audio resumes); DTMF digits
appear once in the transcript; silence disconnect and the session deadline; transfer to a
human and the spoken fallback; caller hangup finalizing the call and ending the session;
and a replayed or mismatched stream rejected before provider execution. These checks have
not been run against the real carrier.

## Durable campaign dispatch

`tests/test_campaign_dispatch.py` drives the service layer with a pinned clock, a fake
carrier and the local voice registry. It covers idempotency replay/conflict, duplicate
active dials, concurrent claims, duplicate broker delivery, consent evidence and
withdrawal, DNC rechecks, the pause boundary, license expiry/renewal, retry delay and
attempt limits, ambiguous timeouts and operator reconciliation, callback-before-response
and reordered callbacks, worker death before/during/after the carrier request, shared
browser/carrier capacity and reservation transfer, pinned runtime/release, cross-workspace
isolation and legacy consent/destination validation.

`tests/test_campaigns.py` covers the async API contract and worker-drained dispatch;
`tests/test_campaign_dispatch_migration.py` covers migration upgrade/downgrade/upgrade;
`tests/test_diagnostics.py` covers `CAMPAIGN-001`; and `tests/test_backup_database.py`
covers restore quarantine for jobs, attempts and contacts.

```powershell
cd backend
uv run pytest tests/test_campaign_dispatch.py tests/test_campaigns.py `
  tests/test_campaign_dispatch_migration.py tests/test_diagnostics.py `
  tests/test_backup_database.py tests/test_retention.py -p no:cacheprovider
uv run ruff check app tests ../scripts
```

Migration round trip on SQLite:

```powershell
cd backend
$env:ONEONE_DATABASE_URL='sqlite:///./campaign-migration-verification.db'
uv run alembic upgrade head
uv run alembic downgrade f3c5d7e9a1b2
uv run alembic upgrade head
Remove-Item campaign-migration-verification.db
```

Set `ONEONE_TEST_POSTGRES_URL` to the disposable test database to run the PostgreSQL
round trip in `test_campaign_dispatch_migration.py`; without it the case skips.

The real-process Linux harness requires the disposable services, migrations and runtime
role from the sections above, plus the review image:

```powershell
docker build --load -t oneone-campaign-review:local backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:55432/oneone_test'
$env:ONEONE_REDIS_URL='redis://127.0.0.1:56379/0'
backend/.venv/Scripts/python.exe scripts/smoke_campaign_worker.py
```

The harness starts a real Celery `campaign` worker and the recovery loop, and mounts
`backend/tests/campaign_worker_fixture.py` as a deterministic carrier adapter. It
exercises four accepted jobs with one runtime conversation and pinned release each,
duplicate broker delivery, recovery of a claim that expired before the dialing boundary,
an ambiguous attempt whose reservation is held until operator reconciliation, recovery
heartbeat freshness and graceful `SIGTERM` shutdown. It refuses any database except
`oneone_test` under `oneone_app`, uses only the local test Redis and cleans up its
containers and workspace. No Twilio credentials or billable calls are used.

Real Twilio campaign qualification remains separate: verify callback-before-response,
duplicate/reordered callbacks, a deliberately ambiguous timeout followed by Twilio call
list reconciliation, and billing/recording behavior with the capped budget and credentials.

## Encrypted backup and restoration

`tests/test_backup_format.py` covers the versioned bundle/container round trip, wrong
passphrase, header tamper, payload tamper, truncation boundaries, unsupported container and
manifest versions, missing/duplicate/unsafe artifacts, hash and size mismatch, trailing
bytes, Unicode/space paths and a multi-megabyte payload.
`tests/test_backup_database.py` covers PostgreSQL URL parsing/redaction, `PGPASSFILE`
handling, client/server version gates, dump failure cleanup, dump validation, empty-target
checks and post-restore quarantine on SQLite. `tests/test_backup_service.py` covers public
and authenticated inspect, full verification, retention ownership, insufficient storage,
compatibility rejection and credential-decryption counting.

```powershell
cd backend
uv run pytest tests/test_backup_format.py tests/test_backup_database.py tests/test_backup_service.py -p no:cacheprovider
uv run ruff check app tests ../scripts
```

The container end-to-end check uses disposable, uniquely named PostgreSQL containers and
local filesystem state only:

```powershell
docker build --load -t oneone-backup-review:local backend
backend/.venv/Scripts/python.exe scripts/smoke_backup_restore.py
```

It creates and verifies an encrypted archive, exercises wrong credentials, truncation and
tampering, restores into a fresh target and proves login, agent configuration,
published-release identity, knowledge retrieval, conversation history, stored-file
integrity and encrypted provider-credential usability. It prints measured sizes and
durations; pass `--keep` to inspect the disposable containers. Neither path calls a real
provider or cloud service.

## What deterministic tests establish

The BYOK tests exercise encrypted storage, masked read/export/validation responses,
credential rotation/audits, workspace and role checks, endpoint policy, ticket expiry,
transport/origin/authentication checks and replay rejection. HTTP/SSE and Deepgram socket
test doubles exercise knowledge-backed replies, tool assembly/execution, PCM transport
and persisted session results. They do not qualify actual speech, microphone behavior,
English/Hindi accents, Internet latency or carrier calls.

The browser automation host was unavailable during this implementation. Visual UI and
microphone permission/playback checks remain pending. Real provider credentials/credit
and the separately approved AWS/carrier budget are also unavailable. Follow the release
checklist in `IMPLEMENTATION_STATUS.md`; build/test success does not constitute certification.

## Installation diagnostics

`backend/tests/test_diagnostics.py` covers the report contract, status classification,
dependency relationships, bounded per-check deadlines, schema mismatch/uninitialized
schema, database and Redis outages, missing storage, voice draining/stale/no-worker states,
knowledge queue/lease states, optional integration classification, configuration-load
failure, redaction of seeded secrets and credential-bearing URLs, and support-bundle
allowlisting/manifest/log handling/write-failure cleanup.

```powershell
cd backend
uv run pytest tests/test_diagnostics.py -p no:cacheprovider
uv run ruff check app tests ../scripts
```

For a real installation report, use the disposable PostgreSQL/Redis services described in
the section above (or the running Compose installation), then run:

```powershell
cd backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:<port>/oneone_test'
$env:ONEONE_REDIS_URL='redis://127.0.0.1:<redis-port>/0'
$env:ONEONE_VOICE_WORKER_ENABLED='true'
$env:ONEONE_VOICE_WORKER_SECRET='local-verification-only-voice-secret'
uv run python -m app.diagnostics check
uv run python -m app.diagnostics check --json
uv run python -m app.diagnostics bundle --output-dir .\support-bundles
```

Inspect the archive with a zip tool and confirm the manifest allowlist, the absence of all
seeded secret values (including inside exception text and credential URLs), and the size
bound. Stop the database/Redis services and repeat `check` to confirm bounded `unavailable`
results; do not run these checks against customer data. `KNOWLEDGE-001` performs a bounded
Celery liveness ping, so a running `knowledge-worker` (or the Compose stack) is required for
it to report `healthy`; otherwise it reports `unavailable`.

### Workflow conflict keyboard recovery (opt-in)

With Playwright available, run the test against a **disposable local** backend
and frontend database. It registers a fictional workspace and creates one workflow.
It accepts only a literal HTTP loopback origin and blocks other browser destinations.

```sh
ONEONE_UAT_WORKFLOW_WRITE_FIXTURES=1 ONEONE_UAT_WORKFLOW_ORIGIN=http://127.0.0.1:3000 \
  node scripts/workflow_conflict_browser.mjs
```

Set `CHROMIUM_BIN` or `PLAYWRIGHT_MODULE` if your local Playwright installation
needs an explicit browser or module path. The script exercises two editors,
the keyboard Cancel/Escape paths, a mocked load failure, draft preservation and
focus after replacing the draft with the saved workflow.
