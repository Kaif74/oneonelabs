# Operating the development foundation

## Configuration and ownership

Public signup creates a workspace owner, not an installation administrator. Do not
infer installation-admin privilege from the first public signup or from any
workspace role. Installation license administration and installation-identity
changes are a deployment-wide authority designated by either the first-owner
`/setup` claim (a one-time, host-issued code bound to an immutable user id) or
the `ONEONE_LICENSE_ADMIN_EMAILS` allowlist. Production fails closed with
`503 admin_unconfigured` while neither path is configured. Bootstrap environment
variables remain optional development provisioning, not the setup flow. After the
claim, `/setup` becomes a guided installation wizard that derives each step from
server state: public HTTPS configuration and pass admission, the published
release's provider readiness, verified number routing, and an observed inbound
diagnostic call. See Installation administration below.

The browser calls same-origin `/api/v1`. Only Caddy publishes ports in Compose; PostgreSQL,
Redis, backend HTTP and management routes remain private. Set the public hostname/origin
and secure cookies together for HTTPS. No customer-specific public API URL is baked into
the frontend. Development rewrites can use the server-only `ONEONE_API_URL`.

`ONEONE_PROVIDER_ALLOWED_HOSTS` is a JSON list controlled by the deployment administrator,
defaulting to `api.openai.com` and `api.deepgram.com`. Enable a custom hostname only after
validating its owner, authentication, streaming/tool protocol and data-processing terms.
HTTPS public destinations are pinned to the validated IP with Host/SNI preserved. No
redirects or environment HTTP proxies are used for customer provider credentials.

Workspace owners/admins can create, test, rotate and revoke connections. Read APIs never
return keys. The status `connected` means an account probe succeeded; it does not certify
speech quality, code-switching, model access or streaming/tool compatibility. Revocation
removes the stored key and fails subsequent provider resolution. Existing upstream sockets
must be drained separately before revoking the key at the provider itself.

## Database roles and upgrade

Fresh Compose databases run `deploy/postgres-init.sh` to create `oneone_app` and default
table/sequence grants. The migration service alone receives database-owner credentials;
the running API uses `oneone_app`, without superuser or schema/role/database-creation rights.
Use distinct, URL-safe passwords (or percent-encode URL-reserved characters).

For an existing volume, stop API/worker writes, back up the database and encryption key,
and have the database owner provision the runtime role before starting this Compose version:

```sql
CREATE ROLE oneone_app LOGIN PASSWORD '<new-runtime-password>' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
GRANT CONNECT ON DATABASE oneone TO oneone_app;
GRANT USAGE ON SCHEMA public TO oneone_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO oneone_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO oneone_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO oneone_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO oneone_app;
```

Substitute the actual database name and migration owner. Default privileges belong to the
role executing `ALTER DEFAULT PRIVILEGES`, so run it as the migration owner. Do not remove
an existing database volume to trigger initialization. This is a manual development upgrade.
The encrypted local backup/restore workflow is documented in
[encrypted backup and restoration](BACKUP_RESTORE.md); automated off-host delivery and
cloud upgrade acceptance are still pending.

## Secret migration and recovery

`ONEONE_SECRET_KEY` derives the encryption key for integration/provider credentials and
versioned tool auth/header envelopes. Back it up securely, separately from an encrypted
database backup. Losing it makes stored credentials unreadable. Changing it is not a
credential-rotation procedure. Provider credential rotation replaces the customer's API key
while retaining the installation encryption key.

Before an upgrade, stop writes and back up the database/key. Apply schema migrations, then
run (or allow the startup check to run):

```powershell
cd backend
uv run python -m app.tool_secrets
```

The migration updates legacy `tools.auth_secret` and sensitive header values in one database
transaction and is idempotent. It stores `enc:v1:` envelopes. A missing key aborts migration;
runtime decryption rejects plaintext. Keep the backup until verification succeeds. Restoring
requires both the database and its matching encryption key. Deletion of historic backups
that contain old plaintext credentials is part of the operator's retention policy.

## Runtime limits and diagnostics

### Workflow contracts and transitions

Workflow documents are versioned. Existing rows migrate as `schema_version=1` and keep the
original turn-by-turn behavior; new workflows and saves from the editor use version 2.
Pinned releases and started sessions keep the version captured in their execution snapshot,
so editing or republishing a draft does not change a live session or an older release.
Unversioned pinned snapshots are treated as version 1. To adopt version 2 semantics for a
published agent, save the workflow in the editor and publish a new release.

Version 2 semantics:

- A trigger or logic node resolves its outgoing branch before the model reply. Branches
  sort by ascending `priority`, then conditioned edges before an unconditional/`always`
  fallback, then declaration order. The first match wins.
- Agent and transfer steps wait for their `completion` condition. The default is `always`,
  which advances after a successful turn. Tool steps wait for the current turn's tool
  call and default to `status=success` for the selected tool.
- Tool conditions inspect only tool events from the current turn. Status-only conditions
  are supported. Result fields use dotted paths and typed comparisons; there is no code,
  template or expression evaluation. When a tool is called more than once in a turn, the
  last matching call is evaluated.
- A failed tool step may advance only through an explicitly conditioned branch (for
  example `status=error`). An unconditional fallback is not taken on failure. A missing
  call, missing field or type mismatch leaves the step waiting.
- An end node terminates the session only after a satisfied transition reaches it. A
  successful `end_call` still terminates independently.
- Bounds: 25 automatic transitions per turn, 200 transitions per session, 50 retained
  transition-evidence entries and 100 visited nodes. Hitting a bound records
  `limit_reached`/`limit_detail` in state and stops automatic advancement.
- State persists only when a turn finalizes successfully and is not blocked. Provider
  errors, cancellation and input/output guardrail blocks leave the previous step intact so
  the caller can retry. `waiting_reason` and `last_waiting` explain waiting steps.

`GET /api/v1/agents/{id}/workflow` returns `schema_version` and `validation_issues`.
`PUT` requires an owner/admin, normalizes the document, upgrades it to version 2 and
returns 422 for malformed typed conditions. Structural graph errors (duplicate or dangling
ids, invalid entry/end wiring, missing or unavailable tools, mismatched tool conditions,
invalid completion types) are saved and returned as issues so drafts remain editable;
publication and session admission reject any `error` issue with 409. Warnings (legacy graph,
no trigger, logic without fallback) do not block. Runtime replies and
`GET /api/v1/runtime/sessions/{id}` include `workflow_state`; evaluation turn evidence
includes the same state. Transition evidence contains turn, source/target, reason
(`automatic`, `condition`, `fallback`), automatic flag, tool call id and the matched
condition.

This section covers deterministic text behavior only. It does not establish English/Hindi
speech recognition, audio interruption, carrier transfer or telephony timing. The
PostgreSQL runtime-role workflow regression is opt-in; run it with the verification Compose
project before a release.

### Publication and session configuration

Owners/admins publish from the agent Versions screen or `POST /api/v1/agents/{id}/publish`.
`GET /api/v1/agents/{id}/releases` returns release metadata and configuration digests.
Publication requires a workspace LLM connection. Restoring an old draft snapshot does not
change live behavior until that draft is published again. Publication does not itself
activate a paused agent or configure a carrier/channel.

New live sessions require a published release *and* a locally valid OneOne license.
Draft previews and scripted evaluations are also new AI work and are refused while the
installation license is missing, expired, malformed, installation-mismatched,
release-ineligible or clock-anomalous (`403` with a stable `code`). Existing sessions keep
running: turns, reconnects, worker replacement and carrier callbacks are continuations and
are not re-evaluated. Draft previews freeze configuration when
they start, including prompts, provider IDs/model/voice, workflow, guardrails, procedures,
tool definitions and either a ready knowledge-index version reference or a legacy inline
knowledge copy. Later edits or publication affect only later sessions. Release rows reject
updates at the ORM and migrated database layers. Do not copy keys into release payloads.
Existing connection/tool credentials are resolved by reference, allowing explicit
rotation/revocation; removed or disabled dependencies fail closed. New releases and sessions
pin an immutable workspace index version (schema 2), so the former 8 MB inline-vector limit no
longer applies to them. Legacy schema-1 snapshots retain their inline chunks/vectors and remain
readable. A changed embedding provider configuration fails explicitly instead of reinterpreting
vectors. Deleting or reindexing draft knowledge leaves release/session-pinned versions intact;
those versions are agent configuration and remain until unreferenced or explicitly deleted.
Deleting only source documents is not erasure of content already present in releases,
transcripts or referenced index versions.

Drain existing sessions before this schema upgrade. Pre-upgrade sessions have no execution
snapshot and cannot accept further turns; they can still be ended. Development-only legacy
admission can be enabled with `ONEONE_ALLOW_UNPUBLISHED_AGENTS=true`; production always
requires publication. Evaluations use pinned sessions; historical runs retain their
`legacy` target/tool-mode markers and do not establish evidence for the new execution path.

The Tests screen selects a frozen draft or published release. Evaluations use the configured
LLM account and may incur provider charges. Business tools require explicit result fixtures;
missing fixtures fail tool execution, and lifecycle webhooks are suppressed. Tool schemas
and argument validation still apply. The local `end_call` control remains available without
a fixture. Tool usage counters are not incremented by evaluations; tool-call evidence is
persisted with the evaluation conversation. Fixtures are customer content: never paste keys
or production credentials into them. A passing fixture test does not qualify a live integration.

Single and batch runs default to a 120-second duration budget (maximum 300); batches share
that budget and report skipped tests. Cancellation is cooperative: checks occur between
turns/tool rounds and upstream LLM timeouts are bounded by the remaining budget. Database,
retrieval and network read work can delay return beyond the requested duration. There is
no durable evaluation queue yet. Text latency assertions exclude STT/TTS and carrier time;
they cannot certify the voice latency or interruption targets. See
[scripted evaluation interfaces](EVALUATION_DESIGN.md).

Production requires `ONEONE_REDIS_URL`. Authentication, public traffic and ticket admission
fail closed on Redis failure. Session turn locks prevent parallel execution for the same
runtime session; socket leases prevent two browser transports owning that session. Dev-only
memory fallback does not provide cross-process coordination. The runtime remains unqualified
for multi-replica failover and certified ten-call concurrency. Knowledge ingestion and
campaign dispatch are durable (see below); that does not make individual runtime turns or
non-campaign outbound calls durable.

Preview sockets are bounded to 15 minutes. LLM turns have a 120-second bridge timeout with
bounded upstream read timeouts; cancellation prevents finalizing a cancelled turn, but an
already-executed tool can have effects. Do not retry non-idempotent tools blindly after a
network failure. Complete durable tool idempotency remains a later release gate; campaign
dispatch idempotency is covered in the campaign section below.

Logs use route paths/request IDs, not request bodies. Tickets are subprotocol values, not
URL parameters; keep WebSocket header logging disabled at proxies. Validation errors omit
raw input. Exports omit connection credentials and tool secrets. Do not include populated
environment files, authorization headers or customer content in diagnostics.

`/healthz` checks the database; it does not establish provider readiness. `/metrics` is
process-local and private through Caddy; set `ONEONE_METRICS_TOKEN` for direct scraping.
Encrypted local backup/restore tooling is available through `python -m app.backup` and the
Compose `backup` service; it supports PostgreSQL custom-format dumps, the private knowledge
storage tree and the installation encryption key. Capture records the source installation
identity and refuses a racing identity rotation; restore validates target compatibility
before any destructive step, quarantines document and index-build jobs, and preserves the
installation identity, entitlement and clock state under the documented recovery rules. A
replacement restore for a different installation requires `--allow-identity-change`.
AWS S3 off-host delivery, instance-role qualification and diagnostic-bundle automation
remain unimplemented. See
[encrypted backup and restoration](BACKUP_RESTORE.md).
A local installation-diagnostics command and redacted support-bundle generator are
available for operators; off-host backup automation is still not implemented.

### Installation diagnostics and support bundles

Run bounded, read-only diagnostics inside the backend environment:

```powershell
docker compose exec backend python -m app.diagnostics check
docker compose exec backend python -m app.diagnostics check --json
docker compose exec backend python -m app.diagnostics bundle --output-dir /tmp/oneone-support
docker compose cp backend:/tmp/oneone-support/oneone-support-<timestamp>.zip .
```

The command reuses the same database probe shape as `/healthz`, the Alembic revision
state, the shared Redis voice-worker registry, durable knowledge-job leases, and the
private knowledge storage root. It reports stable check identifiers, per-check duration, status
(`healthy`/`failed`/`unavailable`/`unconfigured`), dependencies, and an actionable
remediation. Checks are read-only: they do not apply migrations, create provider resources,
or write customer data. Each check is time-bounded and a failed dependency does not block
the rest of the report. Optional external provider connectivity is excluded unless
`--external` is passed, and then it performs DNS/TCP checks only, never an authenticated or
billable request.

Support archives contain an explicit allowlist of diagnostic fields and selected
non-sensitive configuration, plus a manifest. Credentials, session/activation tokens,
signing keys, database/Redis connection strings, customer prompts/transcripts/recordings,
uploaded sources, raw environment dumps, and unstructured logs are excluded. See
[installation diagnostics](DIAGNOSTICS.md) for the report contract, field allowlist,
structured-log format, and interpretation of common failures. Review any archive before
sharing it; redaction is best-effort.

## Knowledge ingestion jobs

Knowledge uploads, URL fetches, reindexes and retries are accepted by the API and processed
by a separate Celery worker. The database `knowledge_jobs` row is the durable record of accepted
work; Redis only carries a message with the job and workspace IDs. No upload bytes, fetched
page text, source paths or customer document content are placed on the queue. If the API
commits the job but cannot publish to Redis, the row stays `queued` and the recovery loop
publishes it later. Re-delivered messages are safe because a worker must claim the row with a
conditional update and a claim token.

Compose starts `knowledge-worker` (Celery, `knowledge` queue) and `knowledge-recovery` (a
recovery loop every `ONEONE_KNOWLEDGE_RECOVERY_INTERVAL_SECONDS`). Both use the runtime
database role. Start or restart them with the rest of the stack:

```powershell
docker compose up -d knowledge-worker knowledge-recovery
docker compose logs -f knowledge-worker knowledge-recovery
docker compose stop knowledge-worker knowledge-recovery
```

Run a one-off recovery scan or retention cleanup from the backend environment:

```powershell
cd backend
uv run python -m app.knowledge_jobs recover
uv run python -m app.knowledge_jobs cleanup
```

Recovery republishes `queued` jobs whose dispatch is missing or older than the dispatch grace
period, and requeues `running` jobs whose lease expired. A worker that dies mid-job therefore
does not strand the document. Retries are bounded by `ONEONE_KNOWLEDGE_JOB_MAX_ATTEMPTS`
with database-backed backoff; permanent input failures (for example an unsupported file or a
non-retryable HTTP status) fail immediately with a safe message. A failed reindex leaves the
previous index and chunk count installed, and an explicit retry is available from the UI and
`POST /api/v1/knowledge/jobs/{job_id}/retry`.

Worker tasks have soft/hard time limits just below the configured lease (default 300
seconds; supported lease range 30–3600). Work exceeding that bound fails or is recovered
after lease expiry, subject to the attempt limit. Row locking serializes document edits,
retry, recovery and finalization on PostgreSQL; SQLite is for development and deterministic
tests. Run workers in Linux containers. The worker/recovery containers do not run the API
image's HTTP health check; inspect job progress and worker logs for operational readiness.

Uploads are written to a private directory before the API acknowledges the request. In Compose
this is the `knowledge_storage` volume mounted at `/app/knowledge-storage`; it is never served
by Caddy. Successful upload sources are deleted immediately. Sources for failed jobs remain
until a retry succeeds or `cleanup` removes terminal jobs older than
`ONEONE_KNOWLEDGE_JOB_RETENTION_DAYS`. Back up the database and this volume together, or accept
that retained failed-upload sources must be re-uploaded after a restore.

Retention protects sources still referenced by queued/running retries. Storage deletion
failures retain database references for a later cleanup attempt; document/workspace purge
reports a retryable error rather than silently discarding those references. Run cleanup
periodically; the recovery loop does not schedule retention automatically. A process crash
between writing an upload and committing its job can leave an unreferenced file; automated
orphan-file reconciliation is still pending. Do not erase the storage volume to repair a
single failed job.

Run migrations with the migration service as usual (`docker compose run --rm migrate`); the
knowledge-job and index-version tables are applied by `alembic upgrade head`. The job, index
and retry routes are workspace-scoped API routes, not public management endpoints.

### Local embedding model and immutable index versions

The pinned CPU model is **not** baked into the application image or committed to Git. Compose
provides an `embedding_models` volume at `/app/model-cache` for the API, knowledge worker,
recovery loop and voice workers. Provision it once from a connected host:

```powershell
docker compose --profile embeddings run --rm model-provisioner
# Or copy an already-verified cache to the volume and run only verification:
docker compose --profile embeddings run --rm model-provisioner
```

`app.model_provision` downloads only the hard-coded `Xenova/multilingual-e5-base` revision
`1ec9243030a27d1a115d5c340572074c125b58b2`, verifies every file against recorded SHA-256
digests, and writes `oneone-model-manifest.json`. To enable it, set:

```dotenv
ONEONE_EMBEDDING_PROVIDER=local
ONEONE_EMBEDDING_LOCAL_MODEL_PATH=/app/model-cache/multilingual-e5-base
```

Then restart `backend`, `knowledge-worker`, `knowledge-recovery`, `voice-worker-a` and
`voice-worker-b`. With `ONEONE_EMBEDDING_PROVIDER` empty, an existing local artifact is
auto-detected; otherwise an endpoint is used when configured; otherwise retrieval is
lexical-only. `ONEONE_EMBEDDING_VERIFY_ARTIFACTS=true` re-hashes the artifact at process
start (about 8 seconds cold on the measured host); disable it only when the volume is
integrity-controlled by another mechanism.

The local provider uses `query:`/`passage:` prefixes, mean pooling, L2 normalization, a
512-token truncation limit, batch size 16 (configurable, maximum 128), a 120-second local
inference deadline and `CPUExecutionProvider`. `ONEONE_EMBEDDING_THREADS=0` derives a
bounded thread count (up to 4 on the measured host); set it explicitly when co-locating
workers. Expect roughly 650–700 MiB RSS per process that loads the model. Compose runs one
`knowledge-worker` by default; scale it with `docker compose up --scale knowledge-worker=N`
only after budgeting one model copy per worker, plus the API and any voice workers. Reduce
Celery concurrency or disable local embeddings on memory-constrained hosts.

Document ingestion remains two-stage. A document job installs the mutable draft chunks, marks
the active workspace version stale and requests one serialized workspace index build. The
build copies installed document metadata, chunk text and vectors into `building` rows; it does
not mutate the active version. Activation is atomic and only succeeds when the workspace
source generation and every copied document revision/content hash still match. A stale,
failed or cancelled build clears its own rows and leaves the previous ready version active.
Duplicate delivery and worker death are handled by the same database lease/recovery pattern as
document jobs; one `KnowledgeIndexJob` per workspace coalesces rapid changes.

New publications require an active, fresh ready version. Previews created while a rebuild is
stale freeze the live draft as a schema-1 snapshot. Releases, live sessions and evaluations
store `knowledge_index_version_id`; text, voice and evaluation turns all use the same pinned
retrieval path. Ready versions are immutable at the API and database-trigger layers. A query
whose configured provider/model/revision/artifact/dimensions/prefixes/pooling/normalization
does not match a pinned version fails explicitly rather than mixing vectors. After changing
the embedding model, re-index every document and build a new version; the old version remains
usable until it is superseded or explicitly deleted.

Administrators/owners can inspect, request, activate and delete versions:

```text
GET    /api/v1/knowledge/indexes
POST   /api/v1/knowledge/indexes/build
POST   /api/v1/knowledge/indexes/{version_id}/activate
DELETE /api/v1/knowledge/indexes/{version_id}
```

The active version and versions referenced by releases or any runtime session cannot be
deleted (HTTP 409). Retention cleanup deletes only unreferenced `ready`/`failed` versions older
than `ONEONE_KNOWLEDGE_INDEX_RETENTION_DAYS` (default 30) after terminal build jobs; active
versions and versions referenced by releases or any runtime session are skipped. Run cleanup with:

```powershell
uv run python -m app.knowledge_jobs cleanup
```

The recovery loop scans both document and index jobs. Back up the database and
`knowledge_storage` together; the model cache is reproducible from the pinned revisions and
hashes, but keeping a verified copy shortens cold starts and supports offline recovery.

Encrypted backup preflight treats a queued or running index build as in-flight work, so a
consistent capture drains the `knowledge-worker` (which serves both job kinds) first.
Restore quarantines captured index-build jobs and half-built versions: jobs fail and lose
their lease, `building` versions lose their copied rows and the workspace build pointer is
cleared, while ready versions, the active pointer and release/session references are
preserved. Recovery never resumes a quarantined build; an operator explicitly requests a new
build with `POST /api/v1/knowledge/indexes/build` once the workspace is serving again.

Schema revision `a4d8e2f6b1c9` adds the index tables, identity columns and ready-version
triggers. Existing releases/sessions are not rewritten and keep schema-1 inline snapshots;
no backfill creates versions for legacy workspaces until a source change or explicit build
does so. In a rolling multi-version deployment, deploy readers that understand schema 2 before
writers begin creating it. PostgreSQL-specific immutability triggers and the HNSW index for
`knowledge_index_chunks` are created by the migration; SQLite uses JSON vectors and application
checks.

## Voice workers

The normal `/api/v1/runtime/sessions/{id}/audio` endpoint keeps browser authentication,
origin/role checks and one-use tickets at the API. Compose enables worker routing. The
gateway relays PCM and typed control messages over a private authenticated WebSocket.
Workers resolve pinned provider references and decrypt credentials using the installation
encryption key. Set `ONEONE_VOICE_WORKER_SECRET` to an independent random service key
shared by the gateway and workers. Worker management ports stay inside the Compose network.

The worker runs Deepgram's streaming adapters and a Pipecat 1.14 pipeline for each
finalized caller turn. The pipeline invokes the shared runtime and returns incremental
events for synthesis. This preserves publication, knowledge, tools, guardrails and the
versioned workflow contract. Local single-process audio remains a development option.

Redis atomically assigns an owner and enforces configured worker/workspace/installation
capacity. The default Compose pool has two workers with two slots each, a workspace cap
of two and an installation ceiling of ten. Effective capacity is the minimum of those
limits and available worker slots. Two simultaneous fixture sessions have been exercised
in the container smoke test. Publish higher sizing after load qualification.

Workers renew ownership every five seconds with a twenty-second lease by default. The
lease must exceed three heartbeat intervals. Output checks the current owner. Turn
finalization locks and checks the persisted assignment generation before committing.
Generation floors survive Redis counter resets. HTTP text messages for an assigned voice
session must use its voice connection. A replaced worker cannot finalize a newer assignment.

Apply migration `d2f8b0c4e6a3` before starting this version. Drain active voice sessions
before schema changes or worker-image upgrades. The updated services use these commands.

```sh
docker compose up -d --build backend voice-worker-a voice-worker-b voice-recovery
docker compose logs -f voice-worker-a voice-worker-b voice-recovery
docker compose stop -t 180 voice-worker-a
```

The drain-aware `python -m app.voice_worker` command stops new admission on SIGTERM,
keeps heartbeats running and lets active sessions finish until the drain deadline
(default thirty seconds). It then cancels outstanding work and persists an ended state.
Compose allows 180 seconds for draining and bounded provider/transport cleanup.
Authenticated `POST /internal/drain` starts the same drain operation. Use the service key
as a bearer token on that private endpoint and `/capacity`. `/healthz` checks database
and Redis and returns 503 on failure. `/readyz` additionally checks capacity/drain state.

Worker or gateway loss ends affected sessions when finalization is reachable. The recovery
service checks expired persisted deadlines every thirty seconds and finalizes abandoned
sessions once Redis and PostgreSQL are available. It rechecks the generation, deadline and
live ownership under the row lock. It preserves committed transcripts and records the
failure outcome. Customers start a fresh session after failure. Business tool effects
can precede a disconnect, so recovery does not replay turns or tool calls.

The worker path has deterministic multi-process checks. Real English/Hindi speech quality,
public-network interruption/latency and the ten-call soak remain release gates. See
`VERIFICATION.md` for the disposable test harness and measured fixture results.

## Twilio workspace accounts and call control

Twilio calling uses workspace-owned accounts. Owners/admins create, list, rename, test,
rotate and revoke them under `/api/v1/telephony/carriers/twilio` (`POST`/`GET` for the
collection and `/twilio/{connection_id}` with `/test`, `/rotate`, `/revoke` for the
per-account actions). Credentials are encrypted at rest with `ONEONE_SECRET_KEY` and are
never returned by read APIs; responses expose only whether credentials exist and the last
redacted error. An account is `connected` only after a successful probe against the Twilio
REST API. Revoking an account clears its credentials and marks its verified numbers revoked;
create a new account rather than reusing a revoked one, and drain any in-flight carrier
sockets separately at the provider.

A number becomes routable only after ownership is verified through the Twilio REST API.
`POST .../twilio/{connection_id}/numbers` registers and verifies a number,
`.../numbers/{registration_id}/verify` re-verifies, and `.../numbers/{registration_id}/revoke`
stops routing. Verification confirms the account owns the number and that voice is enabled;
a failure fails the registration closed and nothing is trusted from the stored number
record. Connect a workspace account and verify a number before enabling inbound or outbound
calling.

Set `ONEONE_TELEPHONY_PUBLIC_BASE_URL` to the exact externally visible base URL Twilio calls
(for example `https://app.example.com`). It is authoritative for reconstructing the signed
callback URL; `ONEONE_TELEPHONY_WEBHOOK_BASE_URL` remains a compatibility alias. The
signature is computed over this configured public URL, and forwarded headers
(`X-Forwarded-*`) are never trusted, so the proxy must forward the original path and any
query string unchanged. In production an unset public base URL makes callbacks fail closed
rather than infer the internal host.

`POST /api/v1/telephony/twilio/inbound` verifies the Twilio signature, resolves a verified
workspace number, and creates at most one call per signed delivery (idempotent, deduplicated
by call SID). Routing requires an existing, non-paused agent with a published release;
otherwise the response is a configured human-destination `Dial` or the spoken fallback in
`ONEONE_TELEPHONY_UNAVAILABLE_MESSAGE`. `POST /api/v1/telephony/twilio/status` verifies the
signature and account, deduplicates deliveries, and applies a state machine whose terminal
states are absorbing: late or out-of-order events are recorded but never reopen an ended
call. Outbound calls persist the call row before the carrier dial so an early callback can
reconcile; a dial timeout with no response is recorded as `carrier_request_state="ambiguous"`
and must not be redialed automatically.

To migrate an older installation that used installation-level Twilio credentials, set
`ONEONE_TWILIO_ACCOUNT_SID`/`ONEONE_TWILIO_AUTH_TOKEN` and temporarily set
`ONEONE_ALLOW_INSTALLATION_TWILIO=true`, then call
`POST /api/v1/telephony/carriers/twilio/import-installation`. Only existing Twilio numbers
whose configured account SID matches the installation account are considered, and ownership
is still verified through Twilio. Turn the flag back off after importing.

Known limitation: a Twilio account SID is currently unique across the whole installation,
so a workspace that registers an SID prevents any other workspace from registering the same
SID. Treat account SIDs as installation-scoped secret identifiers, and recover a
mis-registered SID through operator-level database access until per-workspace account
ownership is implemented.

### Production carrier media (Twilio Media Streams)

Inbound and individual outbound Twilio calls exchange real audio through the same
dedicated voice-worker pool as browser audio. The path is:

```text
Twilio voice webhook / outbound dial
  -> TwiML <Connect><Stream url="wss://.../api/v1/telephony/twilio/stream">
       customParameters: token (signed, short-lived, single use), call_id
  -> API validates token + stored bindings
  -> voice_gateway.relay_voice_session  (worker pool)
     or deepgram_audio.stream_deepgram  (single-process fallback)
  -> shared runtime turn: pinned release, knowledge, tools, workflows, guardrails
```

Routing requirements:

- Set `ONEONE_TELEPHONY_PUBLIC_BASE_URL` to the exact externally visible origin.
  The stream URL is derived from it (`https://` becomes `wss://`) and must be
  reachable from Twilio. Override with `ONEONE_TELEPHONY_MEDIA_URL` only when the
  media host differs; it must be a `ws(s)` URL.
- The reverse proxy must pass WebSocket upgrades for
  `/api/v1/telephony/twilio/stream` unchanged. The bundled Caddyfile only blocks
  the legacy `/api/v1/telephony/twilio/media` path; the production stream path is
  proxied to the API like any other `/api/v1/*` request.
- Outbound Twilio calls use `/api/v1/telephony/twilio/voice?call_id=...` as the
  `Url` when `ONEONE_TELEPHONY_VOICE_URL` is empty. Inbound calls emit the stream
  TwiML directly from the signed inbound webhook response.

Authorization uses a short-lived (`ONEONE_TELEPHONY_MEDIA_TOKEN_TTL_SECONDS`,
default 120 seconds), HMAC-SHA256-signed, single-use token bound to the verified
Twilio account, call SID, workspace, phone number, call, runtime session, pinned
release and ownership generation. The token travels only in the stream custom
parameters; carrier credentials and the signing secret never appear in URLs or
browser responses. The signing secret is `ONEONE_VOICE_WORKER_SECRET` when set,
otherwise `ONEONE_SECRET_KEY`. Single-use tracking uses the shared Redis registry
when `ONEONE_REDIS_URL` is set (required when running more than one API replica);
without Redis it is process-local. The stream endpoint validates every binding and the
persisted license-admission evidence before any provider execution, rejects
forged, replayed, expired, cross-workspace, mismatched, terminal-call and
duplicate-owner connections, and closes with the codes below. Keep the worker
management ports private; only the API is publicly reachable.

| Close code | Meaning |
| --- | --- |
| 4400 | Malformed handshake, unsupported audio format or handshake timeout |
| 4403 | Media authorization/secret missing or audio disabled |
| 4404 | Unknown call/session/number target |
| 4409 | Expired or already-used token, stale generation, ended session or terminal call |
| 1011 | Unhandled provider/transport failure (call finalized with an operator-safe outcome) |

Behavior and environment:

- Call setup creates exactly one admitted runtime conversation per call
  (`calls.runtime_session_id`, `calls.conversation_id`) so media attaches to a
  licensed session. Admission is never re-evaluated and the absolute session
  deadline is never reset by a media connection. Sessions without persisted
  admission evidence are rejected unless `ONEONE_LICENSE_DEV_MODE=true`. The
  workspace cap (default 2) and installation ceiling (default 10) are shared with
  browser sessions; effective concurrency is also bounded by live worker slots.
- Audio is Twilio G.711 μ-law 8 kHz mono. The adapter decodes to mono PCM16 at the
  pipeline rate and re-encodes outbound audio into 20 ms μ-law frames. Audio
  events are never sent to the browser; the browser protocol is unchanged.
- Caller interruption sends `audio.interrupted` through the worker path and the
  adapter emits Twilio `clear`, so queued playback cannot resume. Playback start
  emits a `mark`.
- DTMF (`0-9*#ABCD`) is recorded as typed transcript entries, capped at 32 digits
  per call; other digits are ignored. Disable with
  `ONEONE_TELEPHONY_DTMF_ENABLED=false`.
- A call with no inbound audio and no active playback disconnects after
  `ONEONE_TELEPHONY_SILENCE_TIMEOUT_SECONDS` (default 30, `0` disables). Audible
  silence prompts need a worker TTS prompt API and are not implemented yet.
- The original absolute runtime-session deadline (`ONEONE_RUNTIME_SESSION_MAX_SECONDS`)
  is enforced during media; reaching it closes the transport and finalizes the
  call and session once.
- `POST /api/v1/telephony/calls/{call_id}/transfer` updates the live Twilio call to
  `<Dial>` the destination from the request or the number's configured
  `human_destination`, then plays the configured spoken fallback if that fails.
  The call outcome is persisted as `Transferred` or `Transfer failed`; raw carrier
  responses are never stored or returned. An unavailable or expired inbound route
  still uses the same human/spoken fallback path at webhook time.
- On caller disconnect, carrier `stop`/error, provider failure, worker death,
  gateway loss, expired ownership or a database/Redis outage the adapter closes
  the socket, finalizes the call once and ends the runtime session once. Committed
  transcripts and workflow state are preserved. Business tools are never replayed
  and an ambiguous outbound dial is never redialed automatically.

Apply migration `f3c5d7e9a1b2` before enabling carrier media. The API and worker
services share the same image and migration command:

```sh
docker compose run --rm backend alembic upgrade head
docker compose up -d --build backend voice-worker-a voice-worker-b voice-recovery
docker compose logs -f backend voice-worker-a voice-worker-b
```

Diagnostics: `python -m app.diagnostics` (or the support bundle) reports telephony
configuration without secret values. A rejected stream is logged at
`oneone.carrier_media` with the call id and an operator-safe reason; media
authorization details are never logged. The deterministic transport suite covers
this path, but real Twilio qualification (live inbound/outbound audio, network
interruption, DTMF, transfer, disconnect) still requires a capped budget and
credentials and has not been run.

The legacy Twilio Media Streams WebSocket is a private development path, not the
production carrier-audio path. It stays disabled unless
`ONEONE_TELEPHONY_LEGACY_MEDIA_ENABLED=true` and a non-empty
`ONEONE_TELEPHONY_MEDIA_TOKEN` are both set; enabling the flag without a token
fails startup. The production path above does not use it.
## Campaign dispatch

Campaign start/resume/dial is durable. `POST /api/v1/campaigns/{id}/run` and
`POST /api/v1/campaigns/{id}/dial` record the request, queue one job per eligible
contact and return `202` before any carrier request. `POST /api/v1/campaigns/{id}/resume`
is the explicit authorized action that un-pauses a campaign; license renewal never
resumes it automatically. The worker rechecks every precondition immediately before
each dial:

* campaign `status == "running"` and no pause reason;
* contact consent evidence (source and timestamp) not withdrawn, with the campaign
  flag used only as a documented legacy fallback;
* DNC and destination permissions;
* calling window in the campaign timezone;
* attempt limit and persisted retry delay;
* license admission;
* workspace (default 2) and installation (default 10) voice capacity.

### Automatic refill after an explicit start

Start/Resume explicitly admits the current audience. If the initial batch limit
leaves eligible first attempts unqueued, recovery fills available ready slots on
its normal tick without requiring another click. It records which contacts were
left in that start; newly imported or replaced contacts are not silently added
to it. A campaign already marked running before this change is not opted in:
pause and explicitly Resume it to start the remaining audience. Run and Dial
stay bounded, one-off requests and do not opt a campaign in.

The configured resume batch limit also bounds refill. Queued (including
capacity-deferred), claimed, in-flight and unresolved work consume slots.
A not-yet-due scheduled retry retains its due time without taking a slot.
Recovery only queues inside the calling
window, checks current eligibility again, and never places a call itself. The
same existing worker and capacity guards handle every job. Planning dates
do not start campaigns. Paused or held campaigns require an explicit Resume;
recovery does not treat a carrier failure, expired license, or missed plan as
permission to start. The recovery heartbeat output includes a `refilled` count
of newly persisted jobs.

### Queue, worker and recovery processes

Compose runs three relevant services:

| Service | Command | Purpose |
| --- | --- | --- |
| `backend` | API | Enqueues jobs and serves dispatch status/reconciliation |
| `campaign-worker` | `celery -A app.celery_app:celery_app worker --queues=campaign --concurrency=2 --prefetch-multiplier=1` | Claims jobs and performs the shared outbound call setup |
| `campaign-recovery` | `python -m app.campaign_recovery --loop --heartbeat-file ...` | Re-publishes queued work, requeues expired pre-dial claims, marks expired in-flight dials ambiguous |

```sh
docker compose run --rm backend alembic upgrade head
docker compose up -d --build backend campaign-worker campaign-recovery
docker compose logs -f backend campaign-worker campaign-recovery
```

The worker is a normal Celery prefork worker with `acks_late`, `reject_on_worker_lost`
and `prefetch_multiplier=1`; it drains on `SIGTERM` within the 60-second stop grace
period. The recovery loop writes a heartbeat file used by its container health check.
Do not scale the recovery loop to multiple replicas without reviewing the row-level
compare-and-update behavior; the worker itself may be scaled.

Broker messages carry only the job id and workspace id. Contact numbers, consent
evidence, carrier errors and attempt history stay in PostgreSQL. A missing broker
message is recovered by the loop; a duplicate delivery is a no-op because the job row
is the source of truth.

### Job and attempt states

`CampaignDispatchJob` moves `queued -> claimed -> dialing -> accepted -> terminal`, or
`queued/claimed -> cancelled/blocked`, or `dialing -> ambiguous`. `CampaignAttempt`
follows the same shape and keeps attempt history after terminal completion. Terminal
attempt state is absorbing; duplicate, reordered and late callbacks update carrier
metadata without reopening it.

`dialing` is the in-flight boundary. Pause, cancellation, consent withdrawal, DNC
changes and license expiry cancel `queued` and `claimed` work and invalidate claims,
but cannot undo a carrier request that may already have been sent. A crash after the
call row is committed is therefore ambiguous, not safely retryable.

### Ambiguous calls and operator reconciliation

Twilio's `POST /Calls` has no documented idempotency key, so a retry after a timeout
could place a second call. An ambiguous attempt is never redialed automatically. Its
capacity reservation is held for `ONEONE_CAMPAIGN_AMBIGUOUS_HOLD_SECONDS` (default
3600). To reconcile, compare the attempt's `to_number`, `from_number` and dial time
with the Twilio Console or the REST call list (`To`, `From`, `StartTime`), then call:

```http
POST /api/v1/campaigns/{campaign_id}/attempts/{attempt_id}/reconcile
{"resolution": "no_call" | "call_placed" | "cancelled", "provider_call_id": "CA...", "note": "..."}
```

`no_call` proves no carrier call exists, releases the hold and safely retries subject
to the attempt limit. `call_placed` attaches the carrier SID and leaves the lifecycle
to signed callbacks. `cancelled` stops the contact without another dial. Record the
evidence in `note`; the endpoint requires a management role and is workspace-scoped.
Reconciliation is refused while a dispatch worker holds a live dialing lease. Wait
for recovery to mark the request uncertain, then verify its carrier outcome before
releasing it. A `call_placed` resolution cannot replace a previously recorded SID.

### Idempotency and retention

`run`, `dial` and `resume` accept an optional `Idempotency-Key` header. The scope is
workspace + campaign + action + key. A replay with the same request payload returns
the stored response and `replayed=true`; a different payload returns `409`
`idempotency_conflict`. Request rows are retained for
`ONEONE_CAMPAIGN_REQUEST_RETENTION_DAYS` (default 7). Terminal job/attempt history is
retained for `ONEONE_CAMPAIGN_RECORD_RETENTION_DAYS` (default 365); unresolved attempts, their dispatch jobs and their calls are kept until an operator
resolves the review; record retention can then remove the dispatch bookkeeping.

### Capacity

Campaign calls share the browser/voice registry limits. The shared outbound setup
reserves capacity *before* creating the call row, using the runtime session id (or a
generated call id) as the reservation id. Admission promotes that reservation without
double counting. A terminal or rejected call releases it; an ambiguous call extends
it. A capacity denial leaves the job `queued` and retries after
`ONEONE_CAMPAIGN_CAPACITY_RETRY_SECONDS` (default 15). The configured worker-pool
ceiling still applies, so effective concurrency is the lower of the registry and live
worker slots.

### Pause, cancellation, license and restore

* `POST /campaigns/{id}/pause` cancels queued/claimed jobs and records the pause
  reason. In-flight `dialing` work is left to finish or become ambiguous.
* License denial pauses the campaign with `pause_reason="license"` and blocks pending
  work. Renewal requires an explicit authorized `resume`; the worker then rechecks
  consent, DNC, window, capacity and license before the next dial.
* A Twilio dial explicitly rejected for account access (HTTP 401 or HTTP 403
  with error 20003) or an inactive account (error 20005) pauses only that campaign
  with the reason "carrier authentication" or "carrier account inactive". Check
  the selected number's carrier connection, permissions, and account/billing status
  before manually resuming. Pending jobs keep their due times; the rejected request
  stays in history but does not spend a contact attempt. Accepted or ambiguous calls
  stay untouched. Generic destination/permission errors, throttles, timeouts, and
  5xx responses do not trigger this hold. No credential change or recovery task
  resumes a campaign automatically. If a later signed callback reports a
  call for the rejected attempt, the carrier ID is retained and that contact
  is held for review. This does not reopen the closed runtime or take over a
  newer in-flight worker. Review the carrier's record before cancelling the
  held contact; the conflicting receipt cannot be treated as "no call placed".
* Restore quarantine marks active dispatch jobs `blocked` with
  `pause_reason="restore_review"`, active attempts ambiguous, matching contacts
  ambiguous, and running campaigns paused. Restored jobs never dial until an operator
  reviews them and explicitly resumes the campaign.
* Deleting a campaign cancels its pending dispatch first.

### Status and diagnostics

`GET /api/v1/campaigns/{id}/dispatch` returns queue progress, recent jobs and attempts,
including pause reasons, carrier state and reconciliation metadata. The campaign UI
shows queued work, progress, uncertainty and actionable failures, and exposes the
reconcile action to managers.

`python -m app.diagnostics` adds `CAMPAIGN-001`, which reports expired leases, stalled
queued jobs, ambiguous attempts and blocked jobs. It never creates a database file and
never changes dispatch state. See [DIAGNOSTICS.md](DIAGNOSTICS.md).

### Environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `ONEONE_CAMPAIGN_JOB_LEASE_SECONDS` | 120 | Claim lease; must exceed a normal setup+carrier request |
| `ONEONE_CAMPAIGN_RECOVERY_INTERVAL_SECONDS` | 30 | Recovery loop interval |
| `ONEONE_CAMPAIGN_DISPATCH_GRACE_SECONDS` | 30 | Grace before re-publishing queued jobs |
| `ONEONE_CAMPAIGN_REQUEST_RETENTION_DAYS` | 7 | Idempotency request retention |
| `ONEONE_CAMPAIGN_RECORD_RETENTION_DAYS` | 365 | Terminal job/attempt retention |
| `ONEONE_CAMPAIGN_CAPACITY_RETRY_SECONDS` | 15 | Capacity retry delay |
| `ONEONE_CAMPAIGN_AMBIGUOUS_HOLD_SECONDS` | 3600 | Ambiguous capacity hold |
| `ONEONE_CAMPAIGN_RESUME_BATCH_LIMIT` | 25 | Jobs requeued per resume batch |
| `ONEONE_VOICE_RESERVATION_TTL_SECONDS` | 300 | Pending reservation expiry |

Real Twilio campaign qualification (dial, callback ordering, billing) still requires
a separately agreed capped budget, credentials and a publicly reachable media URL.

## Private call recordings

Recording is configured on by default but starts only after the per-call policy's
disclosure/consent prerequisites are satisfied. See
[CALL_RECORDINGS.md](CALL_RECORDINGS.md) for the full contract, state machine,
storage/authorization design, deletion/retention behavior and behavior matrix.
Deployment notes:

- Apply migration `d4a8c2e6f1b9` (`cd backend && uv run alembic upgrade head`).
- Run the recording worker with the Celery `recordings` queue; it processes
  `start`, `retrieve` and `delete` jobs. Recovery is
  `python -m app.recording_jobs recover`; retention is
  `python -m app.recording_jobs retention` or the shared `python -m app.retention`.
- Filesystem media defaults inside `ONEONE_KNOWLEDGE_STORAGE_DIR`, so the existing
  encrypted backup archive already covers it. For S3, use a private bucket that
  blocks all public access and supply only the standard AWS credential chain; S3
  media is not part of the local archive.
- `RECORDING-001` in `python -m app.diagnostics` reports storage readiness,
  expired job leases and a stalled queue without mutating media.

Required configuration:

| Variable | Default | Purpose |
| --- | --- | --- |
| `ONEONE_RECORDING_STORAGE_BACKEND` | `filesystem` | `filesystem` or `s3` |
| `ONEONE_RECORDING_STORAGE_DIR` | `knowledge-storage/recordings` | Filesystem root |
| `ONEONE_RECORDING_S3_BUCKET` | — | Private S3 bucket (required for `s3`) |
| `ONEONE_RECORDING_MAX_BYTES` | 200000000 | Download size bound |
| `ONEONE_RECORDING_JOB_MAX_ATTEMPTS` | 5 | Bounded job retries |
| `ONEONE_RECORDING_JOB_LEASE_SECONDS` | 300 | Claim lease before recovery |
| `ONEONE_RECORDING_RETENTION_SWEEP_LIMIT` | 500 | Expiry rows per sweep |

## Licensing

The pass licensing service is separate from the customer installation. See
[LICENSING.md](LICENSING.md) for the signed format, activation/renewal
semantics, clock policy, the deployment-administrator boundary, and the future
admission hook.

### Installation administration

License administration is deployment-wide. The recommended path is the
first-owner setup: the host operator issues a one-time code for an existing
account, and that account claims it at `/setup`.

```bash
# Inside the backend container, after migrations:
python -m app.installation_cli issue-code --email owner@example.com
python -m app.installation_cli status --email owner@example.com
python -m app.installation_cli clear-administrator --confirm clear-installation-administrator
```

The command prints the plaintext code once; only its digest and the intended
account's immutable user id are stored. The code expires
(`ONEONE_INSTALLATION_SETUP_CODE_TTL_MINUTES`, default 60) and reissuing a code
invalidates the outstanding one for that account. Deliver it privately, open
`/setup` while signed in as that account, select an owned workspace, and claim.
Concurrent submissions produce exactly one winner. After the claim the same
page becomes the guided wizard. It is available only to the interactive
deployment administrator and derives progress from server state, so a refresh
or restart resumes where the installation actually is:

1. **HTTPS and pass** — verifies that `ONEONE_CORS_ORIGINS` includes the browser
   origin, `ONEONE_ALLOWED_HOSTS` allows the frontend and Twilio callback and
   media hosts, and secure cookies are enabled. A `ONEONE_TELEPHONY_MEDIA_URL`
   override must be a `wss://` URL without credentials, a query, or a fragment.
   The server checks reachability of the frontend and callback origins. The
   diagnostic call verifies access from Twilio. Activate or renew with the
   existing license endpoints.
2. **Providers and release** — selects an agent, shows the connections and
   models pinned in the published release, and checks its voice readiness.
   Run **Test connection** in **Settings > AI connections** for each pinned
   provider before routing a number. Test a connection again after rotating
   its credentials. Publish the release that will take the call.
3. **Number and call** — route a verified Twilio number to a call-ready published
   agent. Replacing a live route requires confirmation of its current assignment.
   Select **Start diagnostic**, dial the number, and enter the displayed keypad
   code including both `#` keys. Ask the agent a question, listen to the reply,
   hang up, and select **Check for the call**. The code expires after ten minutes.
   Setup verifies a recognized caller turn and Twilio's acknowledgement of reply
   playback on the selected number and release. Selections and the pending
   diagnostic survive a refresh.

Wizard status is `GET /api/v1/installation/wizard`, reachability is
`POST /api/v1/installation/wizard/https-check`, routing is
`POST /api/v1/installation/wizard/route`, and diagnostic initiation is
`POST /api/v1/installation/wizard/diagnostic`. Provider credentials are entered in
Settings > AI connections; activation tokens and provider secrets never appear
in wizard status, URLs, or logs. See [LICENSING.md](LICENSING.md) for the full
lifecycle and recovery, including clearing the binding with trusted host access.

`ONEONE_LICENSE_ADMIN_EMAILS` remains supported as a JSON array of designated
administrator addresses for existing installations and recovery:

```dotenv
ONEONE_LICENSE_ADMIN_EMAILS=["owner@example.com"]
```

Either way the account must hold at least the `admin` role in the workspace its
session selects and must not use a workspace API key. When neither path is
configured, production answers `503 admin_unconfigured` for activation,
renewal, and identity rotation; status stays readable and login/data remain
available. Development keeps the historical workspace-owner fallback so
existing local flows keep working.

### Runtime admission and expiry

Every new AI session and outbound dial requires a valid local entitlement. The
check uses `app/licensing/admission.py`, performs no network I/O, and runs once
when work is created:

* `POST /api/v1/runtime/sessions` (preview or live), the public channel session
  route and scripted evaluations return `403` with `code`, `reason` and
  `retryable` when admission fails.
* Twilio inbound calls return the configured human destination or spoken
  unavailable message and are recorded as `missed`; no AI session starts.
* `POST /telephony/numbers/{id}/test-call` and both campaign dispatch routes
  recheck admission immediately before the carrier request.
* A blocked campaign dispatch persists `status="paused"`, `pause_reason="license"`
  and `paused_at`. Renewal never resumes it; an authorized
  `POST /campaigns/{id}/resume` (or `PATCH` to `running`) is required, and
  consent, DNC, calling-window, capacity and license are rechecked before the
  next dial.

Active calls and sessions finish normally, bounded by the absolute session
deadline persisted at admission (`ONEONE_RUNTIME_SESSION_MAX_SECONDS`, default
900; reconnects keep the original deadline). Admission evidence (entitlement
id, expiry and check time) is stored on admitted runtime sessions and on
admitted individual, campaign and inbound calls. Authentication, agents,
knowledge, conversations, call records/recordings, exports, settings, status,
activation, renewal and administrator recovery remain available after expiry.
`GET /api/v1/license/status` exposes `admission_allowed`, `admission_reason` and
`admission_message`; `GET /api/v1/runtime/status` exposes `license_admitted`,
`license_reason` and `license_message`. The diagnostics command adds a
read-only `LICENSE-001` check.

`ONEONE_LICENSE_DEV_MODE=true` is the only bypass and is refused in production.
Provider/carrier charges continue independently after OneOne access expires.

### Key custody

* Generate the signing keyring once with
  `python -m license_service.cli keygen --kid <id> --out-dir <private-dir>`.
* Store `private-keys.json` in the operator's secret manager or an encrypted
  volume with mode `0600`. Never commit it, bake it into an image, or place it
  on the customer host.
* Distribute only `public-keys.json` to customer installations. Pin it as a
  read-only file outside the application directory and record its digest.
* Keep a second copy of the keyring in the same encrypted backup system as the
  licensing database. Losing both makes future issuance impossible; already
  installed entitlements still verify until expiry.
* Rotate by publishing the new public key first, then switching
  `ONEONE_LICENSE_ACTIVE_KID`, then retiring the old public key only after all
  old entitlements expire.

### Backups and restore order

Back up the licensing service database, the signing keyring, and the customer
database. Restore the licensing service and keyring first, then the customer
database; previously issued entitlements verify offline regardless of service
availability.

### Revocation and recovery

`revoke-pass` stops future activation and renewal. It cannot reach an
entitlement already installed on a disconnected customer host; that expires
normally. If a customer loses its database, rotate the installation identity
and issue a replacement pass. Activation tokens are stored hashed, so the
original token cannot be recovered.

### Monitoring

Alert on `/healthz` failures, `clock_anomaly` status responses, repeated
`invalid_token`/`installation_mismatch` activation errors, and passes nearing
expiry. Do not log activation tokens, admin bearer tokens, private keys, or
token hashes. The licensing service is a separate single-purpose deployment;
do not co-locate it with the customer database.

## Carrier restrictions

Twilio Media Streams, human transfer, durable campaign dispatch and private recordings
are implemented. Live carrier and speech acceptance is pending.
Twilio callbacks verify request signatures, resolve verified workspace numbers and
deduplicate deliveries. The legacy media WebSocket is disabled by default. The
public Caddy route rejects that legacy media WebSocket with 503; browser tickets do not
authorize carrier streams. Do not expose carrier routes for customer calling until transfer,
recording consent and license-expiry routing pass Milestone 3/5 acceptance, and until live
Twilio verification and carrier-audio qualification complete. New campaigns default to
unconfirmed consent, including the creation UI. For capture setup and lifecycle
behavior, see [private call recordings](CALL_RECORDINGS.md).


### Carrier media review hardening

The built-in voice TwiML endpoint requires a valid Twilio signature and matching
AccountSid/CallSid. Signed early outbound requests can reconcile a pending carrier SID.
The media handshake validates the signature against the configured public stream URL
(converted to its HTTP(S) equivalent), the account binding and the single-use grant.
Reverse proxies must preserve the signature header and the configured public URL.

Carrier connections acquire a shared socket lease. Worker assignment generations are
reported to the adapter and checked under a database row lock during finalization.
Rejected competing connections and stale generations cannot end the live owner's call.
Inbound call/event and runtime creation commit together, so deduplication failure also
rolls back the new conversation and runtime.

Silence timing uses PCM energy with an RMS threshold of 250 on signed 16-bit samples.
Silent media packets keep transport reception active without resetting speech silence.
Playback completion resets the response window. This detector requires real noise and
voice qualification, and audible silence prompts remain a later enhancement.

The Deepgram preview/voice path uses a bundled **Silero VAD** (`onnxruntime`, ONNX
model under `backend/app/assets/silero_vad.onnx`) to detect end-of-speech and send
Deepgram a `Finalize` message, so the final transcript arrives without waiting for
Deepgram's endpointing. Deepgram endpointing (default `ONEONE_DEEPGRAM_ENDPOINTING_MS=1000`)
and `utterance_end` (`1500`) remain as fallbacks; without the model the app falls back
to the faster `300`/`1000` values. Tune `ONEONE_SILERO_VAD_MIN_SILENCE_MS` (default
350) for responsiveness versus cutting callers off, and disable local VAD with
`ONEONE_SILERO_VAD_ENABLED=false` if needed. The turn logs report
`turn retrieval`, `turn pre-llm`, `voice turn first delta`, and `voice tts first audio`
so operators can see where latency is spent.
