# Private call recordings

OneOne captures call recordings only after a per-call recording policy's
prerequisites are satisfied, stores the media privately, and lets authorized
workspace members play, download, export and delete it. This document is the
operator and reviewer reference for the recording contract, the state machine,
storage and authorization, deletion and retention, and the commands used to
inspect or maintain capture.

## Configuration

Workspace defaults are intentionally permissive about *configuration* and
strict about *capture*:

| Setting | Default | Meaning |
| --- | --- | --- |
| `recording_enabled` | `true` | Recording is allowed for this workspace. |
| `recording_consent_mode` | `disclosure` | `none`, `disclosure`, `explicit` or `prior_consent`. |
| `recording_retention_days` | `90` | Media lifetime before expiry (1-3650). |
| `recording_disclosure_text` | a quality/training disclosure | Spoken when disclosure is required. |

Per number, `PhoneNumber.recording_enabled` (default `true`) can opt a line out;
`PhoneNumber.consent_message` overrides the workspace disclosure text.

Authorized workspace administrators can read and update the workspace recording
configuration through the typed retention API (the same endpoint that manages
conversation retention):

```
GET   /api/v1/data/retention
PATCH /api/v1/data/retention
      { "recording_enabled": true,
        "recording_consent_mode": "disclosure",
        "recording_retention_days": 90,
        "recording_disclosure_text": "..." }
```

Settings changes apply to new calls; an in-flight call keeps its immutable policy
snapshot. The settings view exposes the same controls.

Capture process settings (all `ONEONE_`-prefixed):

- `ONEONE_RECORDING_STORAGE_BACKEND`: `filesystem` (default) or `s3`.
- `ONEONE_RECORDING_STORAGE_DIR`: filesystem root. Empty defaults to
  `knowledge-storage/recordings` so the existing backup archive already covers
  media.
- `ONEONE_RECORDING_S3_BUCKET`, `ONEONE_RECORDING_S3_PREFIX`,
  `ONEONE_RECORDING_S3_REGION`, `ONEONE_RECORDING_S3_ENDPOINT_URL`,
  `ONEONE_RECORDING_S3_FORCE_PATH_STYLE`: private S3 target. The bucket must
  block all public access; credentials come only from the AWS credential chain
  (instance role, task role, or local development credentials). No bucket key is
  accepted from configuration or a request.
- `ONEONE_RECORDING_MAX_BYTES` (200 MB), `ONEONE_RECORDING_DOWNLOAD_TIMEOUT_SECONDS`
  (60 s), `ONEONE_RECORDING_DOWNLOAD_REDIRECTS` (2): download bounds.
- `ONEONE_RECORDING_JOB_MAX_ATTEMPTS` (5), `ONEONE_RECORDING_JOB_LEASE_SECONDS`
  (300), `ONEONE_RECORDING_JOB_RETRY_BACKOFF_SECONDS` (30),
  `ONEONE_RECORDING_RECOVERY_INTERVAL_SECONDS` (30): durable job behavior.
- `ONEONE_RECORDING_RETENTION_SWEEP_LIMIT` (500),
  `ONEONE_RECORDING_TOMBSTONE_RETENTION_DAYS` (30),
  `ONEONE_RECORDING_MAX_EXPORT_BYTES` (200 MB): retention and export bounds.

## Consent contract

Disclosure ("this call is recorded") and consent ("you may record me") are
separate. The effective contract is captured in an immutable per-call snapshot
(`call_recording_policies`) created with the call row, before any carrier
request, so later configuration changes never change an in-flight call's
contract.

| Mode | `disclosure_required` | `consent_required` | Capture starts when |
| --- | --- | --- | --- |
| `none` | no | no | Immediately (policy `ready`). |
| `disclosure` | yes | no | Disclosure evidence is recorded. |
| `explicit` | yes | yes | Disclosure **and** a DTMF/API consent grant. |
| `prior_consent` | no | no (evidence required) | Verified campaign/contact prior consent exists. |

Evidence is append-only (`recording_consent_events`). Each event carries a
deterministic `event_key`; a repeated DTMF press, a retried workspace request or
a duplicated carrier callback cannot create a second piece of evidence. A grant
that arrives before disclosure evidence stays blocked with
`blocked_reason=disclosure_missing`. A denial or withdrawal stops capture and
requests deletion of any media already captured.

Typed evidence producers:

- **TwiML disclosure** (`method=twiml`): the inbound/voice TwiML plays the
  disclosure before connecting media; disclosure evidence is recorded when that
  TwiML is served.
- **Caller DTMF** (`method=dtmf`): the explicit-mode gate gathers `1` (grant) or
  `2`/timeout (decline) through `/api/v1/telephony/twilio/recording-gate`.
- **Workspace API** (`method=workspace_api`): authorized members record
  disclosure/consent through `POST /api/v1/calls/{id}/recording/consent`.
- **Campaign prior consent** (`method=campaign_evidence`): derived only when both
  the campaign and the exact contact have durable, non-withdrawn consent
  evidence and the attempt belongs to the same campaign/workspace as the call.

## Capture state machine

```
policy:  pending -> (disabled | blocked | awaiting_disclosure | awaiting_consent
                     | ready -> started -> withdrawn | failed)
media:   requested -> processing -> available -> deletion_pending -> deleted
                                                    \-> expired (retention)
```

- A `ready` policy enqueues a durable **start** job (`recording_jobs.kind=start`)
  and persists a `requested` media row in the same transaction. Nothing contacts
  the carrier from a webhook.
- The start worker claims the job with a conditional update, calls
  `POST /2010-04-01/Accounts/{AccountSid}/Calls/{CallSid}/Recordings.json` with a
  signed `RecordingStatusCallback`, `RecordingStatusCallbackEvent=in-progress
  completed absent`, `RecordingChannels=dual`, `RecordingTrack=both`, then
  durably enqueues **retrieve** in the same finalize transaction.
- A completed or in-progress status callback marks the media `processing` and
  ensures a retrieve job. An `absent` callback marks it failed.
- The retrieve worker downloads the whole recording under a byte/time bound,
  writes it atomically, and only then publishes `available`. A partial download
  never becomes visible.
- Duplicate starts, duplicate callbacks and duplicate broker deliveries are
  idempotent: the conditional claim and the `(account_sid,
  provider_recording_sid)` / active-job unique indexes are the arbiters.
- A worker crash leaves an expiring lease; recovery requeues it. Ambiguous start
  outcomes (`5xx`/timeout) keep the media `requested` and reconcile from
  callbacks rather than issuing a second start.

Recording failures never raise into call execution. They are persisted on the
policy and media row (`failure_reason`, `blocked_reason`) and surfaced by the
recording API and the `RECORDING-001` diagnostic.

## Storage and authorization

Two backends implement one narrow interface (`app/recording_storage.py`):

- **filesystem** — media is written atomically under
  `workspaces/{workspace_id}/recordings/{recording_id}.{ext}`. Keys are generated
  server-side and validated to belong to the requesting workspace.
- **s3** — private-only objects under the configured prefix, encrypted with
  `AES256`; health checks require a complete public-access block.

Browser contracts never contain a storage key, bucket name, carrier credential or
provider media URL. Playback, download and export stream through our own
authenticated endpoints:

- `GET  /api/v1/calls/{id}/recording` — typed lifecycle, policy and consent state.
- `POST /api/v1/calls/{id}/recording/consent` — typed evidence.
- `POST /api/v1/calls/{id}/recording/start` — durable (re)request.
- `GET  /api/v1/calls/{id}/recording/media` — byte-range playback.
- `GET  /api/v1/calls/{id}/recording/download` — bounded attachment.
- `GET  /api/v1/calls/{id}/recording/export` — bounded ZIP (metadata + media).
- `DELETE /api/v1/calls/{id}/recording` — durable deletion (returns `202`).

Every endpoint is workspace-scoped by the authenticated session; a call in
another workspace is invisible. `Call.recording_url` remains a legacy provider
URL and is clearly distinguished from captured media.

## Deletion and retention

Deletion is durable and idempotent. `request_recording_deletion` preserves the
intent (media `deletion_pending`), and a **delete** job removes local and
provider copies in sequence; a failure keeps the intent and retries with backoff.
Deletion is triggered by:

- explicit `DELETE` from the API,
- consent denial or withdrawal,
- conversation deletion (`request_recordings_for_conversation`),
- agent deletion (`request_recordings_for_agent`),
- number deletion (calls removed with the number),
- workspace data purge (conversations/all scopes),
- retention.

Retention (`recordings.expire_recordings`, invoked by `app.retention` and
`python -m app.recording_jobs retention`) queues deletion for media past
`recording_retention_days`, and after `recording_tombstone_retention_days` purges
the tombstone rows. Consent evidence is retained for compliance. A late carrier
callback for a deleted or in-flight-deleted recording is audited but never
recreates media.

Because the recording tables carry application-level references (not database
foreign keys) to calls, policies and numbers, deleting a call, number, agent or
conversation never blocks on recording rows, and the recording rows keep enough
identity (workspace + carrier account) to finish deletion asynchronously.

## Operations

```bash
# Apply the private recordings migration.
cd backend && uv run alembic upgrade head

# Recover expired recording job leases and republish queued jobs.
uv run python -m app.recording_jobs recover

# Queue expiry for retention and purge old tombstones.
uv run python -m app.recording_jobs retention

# Run retention (conversations + dispatch + recording media).
uv run python -m app.retention

# Start the recording worker (Celery queue "recordings").
uv run celery -A app.celery_app worker -Q recordings
```

The recording worker consumes the `recordings` queue and processes `start`,
`retrieve` and `delete` jobs. `RECORDING-001` in `python -m app.diagnostics`
reports storage readiness, expired leases and a stalled queue.

## Backup and restore

Filesystem recording media defaults inside `ONEONE_KNOWLEDGE_STORAGE_DIR`, so the
existing encrypted backup archive already captures it, and restoring the archive
restores the media alongside the database. When a separate
`ONEONE_RECORDING_STORAGE_DIR` is used, include that path in the backup's storage
root (or set the recording directory inside the knowledge storage tree). S3-backed
media is not part of the local archive; enable bucket versioning/replication for
provider-side durability.

## Behavior matrix

| Scenario | Behavior |
| --- | --- |
| Legacy calls with only `recording_url` | No policy; nothing captured. The URL is exposed as `legacy_recording_url`, distinct from captured media. |
| Inbound call, disclosure mode | Media TwiML plays the disclosure before the stream; disclosure evidence is recorded and a start job is enqueued. |
| Inbound call, explicit mode | TwiML redirects to `/voice`, which gathers DTMF; consent then starts capture. |
| Campaign call, `prior_consent` mode | Capture starts only with verified campaign+contact evidence; otherwise blocked and diagnosable. |
| Consent withdrawal mid-call | Capture stops; any media is marked for deletion and removed locally and at the carrier. |
| Interrupted disclosure | If the call ends before readiness, the policy never reaches `ready`; nothing is captured (or, for disclosure mode, capture starts only once the disclosure is served). |
| Transfer | The recording continues on the same call; no separate policy is created for the transfer leg. |
| Provider failure | Persisted as a failed policy/media state; the call continues and the failure is diagnosable and retryable via the API. |

## Review hardening contract (2026-11-21)

Disclosure-mode and explicit-mode calls first receive a `Say` followed by a signed
recording-gate redirect. Returning that TwiML is not disclosure evidence. The
acknowledgement after `Say` records the evidence. Explicit mode then gathers 1/2
with `actionOnEmptyResult=true`; an empty result continues without recording.

Withdrawal immediately revokes private playback and queues durable carrier stop
and deletion. The worker uses Twilio's [recording stop API](https://www.twilio.com/docs/voice/api/recording)
before removing the provider copy. Network failures keep deletion pending. If a
start response or callback supplies a SID after withdrawal or call deletion, it
is attached only to finish cleanup. Deleting media closes that call's capture
policy even after its media tombstone is purged.

Media publication checks worker ownership and policy under database locks before
writing bytes. Deletion derives the deterministic object key if a worker crashed
after writing but before committing metadata. Changing storage backends requires
migrating old objects or restoring their configuration; deletion fails closed on
a backend mismatch. S3 writes verify all four public-access-block settings and
require `s3:GetBucketPublicAccessBlock` as well as object access permissions.

Standard Compose includes `recording-worker` and `recording-recovery` with the
shared private volume and matching S3 configuration:

```bash
docker compose up -d --build backend recording-worker recording-recovery
python -m app.recording_recovery --loop
```

The recovery loop also schedules retention. Backup capture counts recording jobs
as writers. Restore fails captured start jobs, clears leases, and requeues safe
retrieval/deletion work with a fresh bounded retry budget. Runtime admission and
session deadlines still apply; an ended call cannot start capture.
