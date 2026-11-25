# Installation diagnostics and support bundles

Operators can run bounded, read-only checks and generate a redacted support
archive suitable for sharing with OneOne Labs support. The command is private
to the backend environment; it adds no public endpoint.

## Commands

Inside the running Compose installation:

```powershell
# Readable report
docker compose exec backend python -m app.diagnostics check

# Versioned machine-readable report
docker compose exec backend python -m app.diagnostics check --json

# Optional DNS/TCP-only provider reachability (no credentials, no paid request)
docker compose exec backend python -m app.diagnostics check --external

# Generate a redacted archive inside the container
docker compose exec backend python -m app.diagnostics bundle --output-dir /tmp/oneone-support

# Copy it out of the container
docker compose cp backend:/tmp/oneone-support/oneone-support-<timestamp>.zip .\oneone-support.zip
```

From a local backend environment (development SQLite, or a host that can reach
the configured database/Redis):

```powershell
cd backend
uv run python -m app.diagnostics check
uv run python -m app.diagnostics check --json
uv run python -m app.diagnostics bundle --output-dir .\support-bundles
```

The bundle command never overwrites an existing archive. Output files are
created with owner-only permissions where the filesystem supports POSIX modes,
and temporary files are removed on any failure.

Exit codes:

| Code | Meaning |
| --- | --- |
| `0` | Healthy: no check reported `failed` or `unavailable`. |
| `1` | Degraded: at least one check reported `failed` or `unavailable`. |
| `2` | The command could not complete (invalid arguments, bundle write failure). |
| `130` | Interrupted. |

## Report contract

The JSON report is versioned as `oneone.diagnostics/1`. Consumers must ignore
unknown keys; check identifiers are stable and are never reused for a different
check.

Each check reports:

| Field | Meaning |
| --- | --- |
| `id` | Stable diagnostic identifier (for example `DB-001`). |
| `component` | Broad component area (`application`, `configuration`, `database`, `redis`, `storage`, `voice`, `knowledge`). |
| `title` | Human-readable check name. |
| `status` | `healthy`, `failed`, `unavailable`, or `unconfigured`. |
| `duration_ms` | Bounded wall-clock duration of this check. |
| `summary` | Short, redacted result. |
| `remediation` | Actionable operator next step where applicable. |
| `depends_on` | Stable identifiers this check relies on. |
| `details` | Check-specific allowlisted fields. |
| `error` | Normalized, redacted exception text when a check failed. |

Status meanings:

- `healthy` — the component is present and usable.
- `failed` — the component is configured but broken or inconsistent.
- `unavailable` — a configured dependency could not be reached or produced no usable result.
- `unconfigured` — the component is intentionally not configured for this installation.

## Check coverage

| ID | Component | Verifies | Depends on |
| --- | --- | --- | --- |
| `APP-001` | application | Application version, optional build version/commit, Python, platform, environment. | — |
| `CONFIG-001` | configuration | Presence of the installation encryption key, Redis when required, voice worker secret when voice routing is enabled, and bootstrap completeness. Reports presence only. | — |
| `CONFIG-002` | configuration | Ownership lease exceeds three heartbeat intervals, workspace cap does not exceed the installation cap, and the drain window is at least one heartbeat. | `CONFIG-001` |
| `INTEGRATIONS-001` | configuration | Optional LLM, embedding, email, and carrier configuration presence/consistency (for example, Twilio SID and token must be set together, and a carrier media URL override must be `ws(s)`). | - |
| `DB-001` | database | `SELECT 1` connectivity, bounded by a connect timeout. Reports backend and server version only. | — |
| `SCHEMA-001` | database | Reads the Alembic revision and compares it with the image's migration head. Never applies migrations. | `DB-001` |
| `REDIS-001` | redis | `PING` and optional `INFO server`. Production without Redis is `failed`; development without Redis is `unconfigured`. | — |
| `STORAGE-001` | storage | Knowledge storage root exists, is a directory, and is readable/writable/executable for the service user; reports free space. Does not create a probe file. | — |
| `LICENSE-001` | licensing | Local license admission state: status, reason, mode, release eligibility, installation match, clock anomaly, whether new sessions/dials are admitted, and entitlement expiry. Local evaluation only; never returns the signed entitlement, activation tokens, or keys. | `DB-001`, `SCHEMA-001` |
| `VOICE-001` | voice | Registered worker count, capacity, active counts, draining state, and heartbeat freshness from the shared Redis registry. | `CONFIG-001`, `CONFIG-002`, `REDIS-001` |
| `KNOWLEDGE-001` | knowledge | Bounded Celery liveness ping plus `knowledge` queue depth, durable job counts, oldest queued age, and expired leases. | `DB-001`, `SCHEMA-001`, `REDIS-001` |
| `CAMPAIGN-001` | campaigns | Campaign dispatch table presence, job/attempt status counts, expired leases, stalled eligible queued jobs, ambiguous attempts, and blocked jobs. Read-only: it never claims, requeues or dials. | `DB-001`, `SCHEMA-001` |
| `RECORDING-001` | recordings | Private recording storage readiness (filesystem root or private S3 bucket/public-access block) plus recording job/recording status counts and expired leases. Read-only: it never downloads, deletes or requeues media. | `DB-001`, `SCHEMA-001` |
| `EXTERNAL-001` | external | Optional `--external` DNS + TCP 443 reachability of allowlisted provider hosts within a bounded budget. No HTTP request, credential, or billable call. | `CONFIG-001` |

Voice readiness is read from the same Redis keys used by
`app.voice_registry.list_workers`, but the diagnostic does not remove stale
registrations; it reports them so the operator sees the stale heartbeat instead
of losing the worker from the response. Knowledge worker liveness is probed with
a bounded Celery ping (the CLI supplies it); queue depth and durable job leases
are reported alongside, and callers that do not supply a ping fall back to
queue/lease evidence.

## Common failures and remediation

| Symptom | Likely cause | Action |
| --- | --- | --- |
| `DB-001` unavailable | Database container stopped, wrong `ONEONE_DATABASE_URL`, or network/TLS failure. | `docker compose ps db`, then check `docker compose logs db`. |
| `DB-001` failed with authentication text | Wrong runtime role password or role grants. | Re-run `deploy/postgres-init.sh` guidance in `operations.md`; verify `.env`. |
| `SCHEMA-001` failed | Uninitialized schema or application/image ahead of the database. | Back up, stop writes, and run `docker compose run --rm migrate`. |
| `REDIS-001` unavailable/failed | Redis stopped or `ONEONE_REDIS_URL` wrong. In production this is required. | `docker compose ps redis`, `docker compose logs redis`. |
| `STORAGE-001` failed | Missing knowledge volume/directory or wrong permissions. | Mount `knowledge_storage` in Compose or create a private writable directory. Never erase the volume to fix one job. |
| `LICENSE-001` failed | New AI sessions and outbound dials are blocked because the local entitlement is missing, expired, malformed, installation-mismatched, release-ineligible or clock-anomalous. | Activate or renew a pass with a deployment administrator (`POST /api/v1/license/activate`). Login, data, exports and administration remain available. |
| `LICENSE-001` unconfigured | Development licensing mode is enabled, the licensing tables are not migrated, or no administrator is designated in production. | Never enable `ONEONE_LICENSE_DEV_MODE` in production. Apply migrations and designate an administrator: claim a first-owner setup code at `/setup` (`python -m app.installation_cli issue-code --email <address>`) or set `ONEONE_LICENSE_ADMIN_EMAILS`. |
| `VOICE-001` unavailable | No worker registered. | `docker compose logs voice-worker-a voice-worker-b voice-recovery`. |
| `VOICE-001` failed "stale heartbeats" | Worker cannot reach Redis or is stopped. | Restart workers; verify `ONEONE_REDIS_URL` and heartbeat logs. |
| `VOICE-001` failed "draining" | All workers draining for an upgrade. | Wait for calls to end or start replacement workers. |
| `VOICE-001` failed "capacity exhausted" | All slots in use. | Wait for calls to finish or add capacity. |
| `KNOWLEDGE-001` failed expired leases | Recovery loop is not reclaiming work. | Start `knowledge-recovery`; inspect `knowledge-worker` logs. |
| `KNOWLEDGE-001` failed queued without dispatch | Worker/recovery stopped or broker unreachable. | Start `knowledge-worker` and `knowledge-recovery`. |
| `CAMPAIGN-001` failed expired leases | Campaign recovery is not reclaiming abandoned claims. | Start `campaign-recovery`; then review ambiguous attempts before allowing another dial. |
| `CAMPAIGN-001` unavailable stalled queued jobs | Campaign worker stopped, broker unreachable, or queue not consumed. | Start `campaign-worker`, confirm queue depth falls, check Redis connectivity and worker logs. |
| `CAMPAIGN-001` unavailable ambiguous attempts | A carrier request timed out or a worker died after the call row was committed. | Compare To/From/StartTime in Twilio, then reconcile with `no_call`, `call_placed` or `cancelled`; never retry blindly. |
| `CAMPAIGN-001` unavailable blocked jobs | Pending work is blocked by consent, license, capacity or restore review. | Read the campaign pause reason and job error, correct the condition, then explicitly resume. |
| `CONFIG-002` failed | Lease/heartbeat/capacity relationship invalid; the API would not start. | Fix the env values in `.env`; see `operations.md` voice section. |

## Support bundle contents and allowlist

The archive always contains:

| Section | Contents |
| --- | --- |
| `manifest.json` | Bundle format/version, tool version, diagnostic schema version, application identity, collection time, section list, omitted information, redaction policy, size/line limits, log statistics, and per-entry SHA-256. |
| `README.txt` | Sharing guidance. |
| `diagnostics.json` | The versioned diagnostic report. |
| `report.txt` | Readable report with remediation. |
| `installation.json` | Application/build identity plus current and head migration revisions. |
| `migrations.json` | Current revision, head revision, and pending flag. |
| `config.json` | Selected non-sensitive configuration (explicit allowlist). |
| `dependencies.json` | Versions of pinned backend dependencies and Python. |
| `components.json` | Compact per-check status summary. |
| `logs.jsonl` | Optional bounded structured extract only when `--logs` is passed. |

`config.json` includes only: environment, API prefix, database backend (not the
URL), Redis configured boolean, cookie/audio/installation flags, knowledge and
voice numeric limits, secret-presence booleans, integration-presence booleans,
and allowlisted provider hostnames. It never includes connection strings,
credentials, session content, or file paths.

Explicitly excluded (documented in the manifest and `README.txt`): provider
credentials and API keys; session cookies, bearer tokens, and activation
tokens; signing/encryption keys; database and Redis connection strings;
customer prompts, conversations, transcripts, and recordings; uploaded
documents and knowledge source material; raw environment dumps; and
unstructured application logs.

### Optional structured logs

If `--logs <path>` is provided, only bounded JSON Lines are accepted. Each line
must be a JSON object whose keys are a subset of:

```json
{"timestamp": "2026-11-12T12:00:00Z", "level": "ERROR", "event": "db.connect.failed", "component": "database"}
```

Allowed keys are `timestamp`/`ts`, `level` (`DEBUG`, `INFO`, `WARNING`,
`ERROR`, `CRITICAL`), and `event`/`component`/`code`/`check` matching
`^[A-Za-z0-9_.:-]{1,64}$`. Lines with any other key, free-form messages, or
raw exception text are skipped. At most 256 KiB and 500 lines are included;
larger input is truncated and recorded in the manifest. Raw application logs
are never copied.

## Bounded and read-only behavior

- Every check has an explicit per-check timeout (`--timeout`, default 3s,
  maximum 30s) and a bounded collection deadline. A dependency that hangs
  produces an `unavailable` result instead of blocking the command.
- The optional external probe stops after a bounded budget even if an
  individual DNS lookup is slow; DNS resolution is not separately interruptible,
  so the overall run's wall-clock deadline (at most 300 seconds) is the real
  bound and the command still returns at that deadline.
- At most `--concurrency` checks run at once (default 4, maximum 8).
- A failed dependency still leaves every other result in the report.
- Checks never write customer records, never apply migrations, never create
  provider resources, and never make paid or authenticated provider requests.
- `--external` only performs DNS resolution and a TCP 443 connection. Provider
  account, quota, model, carrier, and speech qualification remain separate,
  explicitly authorized test procedures.

## Samples

Synthetic reports are checked in at:

- [`docs/diagnostics/sample-healthy-report.json`](diagnostics/sample-healthy-report.json)
- [`docs/diagnostics/sample-degraded-report.json`](diagnostics/sample-degraded-report.json)

The checked-in samples were captured before `LICENSE-001` was added; a current
report includes that read-only licensing check with the fields described above.
`INTEGRATIONS-001` now also reports carrier-media configuration presence
(public base URL, media URL override, token TTL, silence timeout, DTMF flag and
signing-secret presence) and fails when a media URL override is not `ws(s)`.

## Remaining integration work

- Extending health coverage for live carrier media sessions. Durable campaign
  dispatch is covered by `CAMPAIGN-001`; call-level media outcomes are recorded on
  the call and logged under `oneone.carrier_media`.
- Adding an optional download endpoint behind the existing deployment
  administrator boundary. This slice intentionally provides only a local
  operator CLI.
- Installing no infrastructure, no subscriptions, and running no paid provider
  or carrier calls.
