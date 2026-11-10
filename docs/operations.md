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
for multi-replica failover, certified ten-call concurrency or durable background dispatch.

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

## Carrier restrictions

Existing carrier/media code is partial and not a supported public calling deployment.
The public Caddy route rejects the legacy media WebSocket with 503. Configure the legacy
media token if exercising its private development route; browser
tickets do not authorize carrier streams. Do not expose carrier routes for customer calling
until signature/session authorization, inbound admission, callback deduplication, transfer,
recording consent and license-expiry routing pass Milestone 3/5 acceptance. New campaigns
default to unconfirmed consent, including the creation UI. Consent evidence and durable
dispatch remain release blockers.
