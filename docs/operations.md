# Operating the development foundation

## Configuration and ownership

Public signup creates a workspace owner, not an installation administrator. This build
does not yet expose installation setup or licensing administration. Do not infer an
installation-admin privilege from the first public signup. Bootstrap environment variables
remain optional development provisioning, not the planned protected single-use setup wizard.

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
an existing database volume to trigger initialization. This is a manual development upgrade;
the planned automated backup/restore/upgrade workflow is not yet available.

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

New live sessions require a published release. Draft previews freeze configuration when
they start, including prompts, provider IDs/model/voice, workflow, guardrails, procedures,
tool definitions and attached knowledge chunks/vectors. Later edits or publication affect
only later sessions. Release rows reject updates at the ORM and migrated database layers.
Do not copy keys into release payloads. Existing connection/tool credentials are resolved
by reference, allowing explicit rotation/revocation; removed or disabled dependencies fail
closed. Knowledge snapshots currently have an 8 MB limit; shared immutable indexes remain
planned. A changed embedding provider configuration fails instead of reinterpreting vectors.
Deleting or reindexing draft knowledge leaves its published/session copy intact. Those
copies are agent configuration and remain until the agent/configuration is deleted; deleting
only source documents is not erasure of content already present in releases or transcripts.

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
for multi-replica failover, certified ten-call concurrency or durable runtime/campaign
dispatch. Knowledge ingestion jobs are durable (see below); that does not make runtime turns
or campaign execution durable.

Preview sockets are bounded to 15 minutes. LLM turns have a 120-second bridge timeout with
bounded upstream read timeouts; cancellation prevents finalizing a cancelled turn, but an
already-executed tool can have effects. Do not retry non-idempotent tools blindly after a
network failure. Complete durable tool/campaign idempotency is a later release gate.

Logs use route paths/request IDs, not request bodies. Tickets are subprotocol values, not
URL parameters; keep WebSocket header logging disabled at proxies. Validation errors omit
raw input. Exports omit connection credentials and tool secrets. Do not include populated
environment files, authorization headers or customer content in diagnostics.

`/healthz` checks the database; it does not establish provider readiness. `/metrics` is
process-local and private through Caddy; set `ONEONE_METRICS_TOKEN` for direct scraping.
No off-host backup or diagnostic-bundle automation is yet implemented.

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
new knowledge-job table is applied by `alembic upgrade head`. The job and retry routes are
workspace-scoped API routes, not public management endpoints. This work does not implement
versioned shared indexes or download a multilingual embedding model; retrieval still uses the
configured embedding provider (or the lexical fallback) and rejects dimension mismatches.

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

The legacy Twilio Media Streams WebSocket is a private development path, not the production
carrier-audio path. It stays disabled unless `ONEONE_TELEPHONY_LEGACY_MEDIA_ENABLED=true`
and a non-empty `ONEONE_TELEPHONY_MEDIA_TOKEN` are both set; enabling the flag without a
token fails startup. Carrier audio is not qualified: real Twilio network verification, live
number-ownership checks and end-to-end audio remain unverified because no live Twilio account
is available in CI.

## Carrier restrictions

Existing carrier/media code is partial and not a supported public calling deployment.
Twilio callbacks now verify request signatures, resolve only verified workspace numbers and
deduplicate deliveries, but the legacy media WebSocket remains disabled by default. The
public Caddy route rejects that legacy media WebSocket with 503; browser tickets do not
authorize carrier streams. Do not expose carrier routes for customer calling until transfer,
recording consent and license-expiry routing pass Milestone 3/5 acceptance, and until live
Twilio verification and carrier-audio qualification complete. New campaigns default to
unconfirmed consent, including the creation UI. Consent evidence and durable dispatch remain
release blockers.
