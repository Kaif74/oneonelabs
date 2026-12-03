# Implementation status and remaining plan — 2026-11-21

This is the merged development baseline for the BYOK browser runtime, knowledge indexes,
Twilio call control, licensing foundation, diagnostics and portable backup tooling.
The product boundaries are Linux
x86-64 CPU hosting, customer-owned provider/carrier accounts, 7-day/30-day activation
passes, English/Hindi and India/US qualification, and an eventual target of 10 simultaneous
calls. Those are targets until the corresponding acceptance exercises pass.

## Current merged baseline

The merged baseline is `08d7ea0` (private call recordings). The customer database
migration head is `d4a8c2e6f1b9` and follows the durable campaign migration
`c9a7e3f1b2d4`.

| Area | Merged implementation | Remaining work |
| --- | --- | --- |
| BYOK and agent execution | Encrypted workspace connections, immutable releases, workflow/tool execution, guardrails, shared browser/carrier workers and scripted text evaluations | Browser microphone coverage, provider qualification, audio evaluations and measured speech performance |
| Knowledge | Durable ingestion, versioned indexes and CPU multilingual embeddings ([PR #8](https://github.com/Kaif74/oneonelabs/pull/8)) | Release-host sizing and final deployment acceptance |
| Twilio calling | Signed inbound/status callbacks, verified number registration flow, shared Media Streams, interruption, DTMF, silence timeout and transfer ([PR #11](https://github.com/Kaif74/oneonelabs/pull/11)) | Live carrier qualification and the Exotel adapter for domestic India calling |
| Campaigns and recordings | Durable dispatch and reconciliation ([PR #12](https://github.com/Kaif74/oneonelabs/pull/12)). Consent-gated private capture, playback, export and deletion ([PR #13](https://github.com/Kaif74/oneonelabs/pull/13)) | Live Twilio/S3 acceptance and the mixed-call soak |
| Access passes | Administrative issuance, local signature verification, activation, renewal and expiry admission ([PR #10](https://github.com/Kaif74/oneonelabs/pull/10)); protected first-owner setup and the guided `/setup` wizard | Checkout, verified payment events and receipts |
| Deployment and operations | Source-based Compose, diagnostics, private storage, encrypted local archives and restore quarantine, and the guided `/setup` installation wizard | Signed images, customer installer, CloudFormation, off-host backups and upgrade/restore acceptance |

The [recordings CI run](https://github.com/Kaif74/oneonelabs/actions/runs/44910619517)
passed seven checks, including the backend suite, frontend build, PostgreSQL migration
and restricted-role checks, real Redis/Celery worker tests and encrypted backup/restore.
See [verification results](VERIFICATION_RESULTS.md) for the exact test revisions and
environments.

The `feature/integration-hardening` slice then added the deployment-administrator boundary,
index-build backup consistency and installation-identity recovery, with focused regressions
and CI coverage for the PostgreSQL runtime role, real Redis, both worker harnesses and
backup/restore acceptance. Its measured results are recorded in
[verification results](VERIFICATION_RESULTS.md).

The stacked `feature/license-admission-enforcement` slice (base: PR #9 head `6112e5f`)
adds runtime admission and expiry enforcement. It introduces customer migration
`e2b4c6d8f0a1`, which adds admission identity/time columns to `runtime_sessions` and `calls`
and `pause_reason`/`paused_at` to `outbound_campaigns`.

The `feature/twilio-voice-media` slice (base: `e71aefb`) adds the production carrier
media path. Migration `f3c5d7e9a1b2` adds `calls.runtime_session_id` and its index.
The new `app/carrier_media.py` mints a short-lived, HMAC-signed, single-use
authorization into `<Connect><Stream>` `customParameters`; the stream endpoint
validates the token plus the stored account/call/workspace/number/session/release
binding before any provider execution, then bridges μ-law audio to
`voice_gateway.relay_voice_session` (worker pool) or `deepgram_audio.stream_deepgram`
(single-process fallback). Inbound calls create their one admitted `Phone` session in
`create_inbound_call`; individual outbound Twilio calls create theirs in `_dial`
before the carrier request. The browser protocol is unchanged and the legacy
`/twilio/media` bridge remains disabled by default.

The `feature/durable-campaign-dispatch` slice (base: `13459f5`) makes campaign
start/resume/dial durable. Customer migration `c9a7e3f1b2d4` adds
`campaign_dispatch_runs`, `campaign_dispatch_jobs` and `campaign_attempts`, contact
consent evidence and retry fields, and `calls.campaign_id`/`campaign_attempt_id`/
`voice_reservation_id`. Partial unique indexes enforce one active job and one active
attempt per contact. The API records the request and returns `202`; a Celery campaign
worker rechecks campaign state, consent, DNC, destination, calling window, attempt
limits, license and shared voice capacity immediately before every dial. The database
is the source of truth and broker messages carry only the job and workspace ids.
`app/outbound_calls.py` is the shared setup path for individual and campaign calls:
runtime session, published-release pinning, admission evidence, capacity reservation,
call row commit, then the carrier request. Twilio `POST /Calls` has no documented
idempotency key, so a timeout or worker death after the call row commits is persisted
as `ambiguous` and never redialed automatically; signed callbacks or explicit operator
reconciliation resolve it. Pause, cancellation, consent withdrawal, DNC changes and
license expiry cancel `queued`/`claimed` work, while `dialing` is the documented
in-flight boundary. Restore quarantine blocks active jobs for explicit review, and
retention/diagnostics/backup counts cover the new records.

The `feature/private-recordings` slice started from the campaign head `aeb34e7`
(PR #12) so campaign recording shares the same call/recording boundary. PR #12 has
since merged to `main`; the recording branch was merged with latest `main`
(`9584862`) before final verification. It adds consent-gated private call
recordings. Customer migration `d4a8c2e6f1b9` (previous head `c9a7e3f1b2d4`) adds
workspace recording configuration and `call_recording_policies`,
`recording_consent_events`, `call_recordings` and `recording_jobs`. The per-call policy is an immutable
snapshot created with the call row; disclosure and consent are separate typed,
append-only, deduplicated evidence. A `ready` policy enqueues a durable **start**
job (never a carrier call from a webhook); the start worker claims it, calls the
Twilio Recordings API with a signed status callback, and durably enqueues
retrieval. Retrieval downloads under byte/time bounds into private filesystem or
private S3 storage and only then publishes `available`. Deletion and retention are
durable jobs that remove local and carrier copies while preserving intent. Browser
contracts expose only typed state and our authenticated media endpoints; no
storage key, bucket, credential or provider URL reaches the browser. See
[private call recordings](CALL_RECORDINGS.md).

## Milestone 0

- [x] Commit the restored UI separately (`fc0f051`) and preserve public signup.
- [x] Replace unsupported completion claims with an implemented/partial/unavailable matrix.
- [x] Generate an offline npm/Python CycloneDX inventory and installed third-party notices.
- [x] Record font/model/container obligations and unresolved redistribution items.
- [x] Add ordinary-price speech/carrier cost inputs and a zero-spend execution report.
- [x] Test local frontend production compilation, real PostgreSQL migrations/runtime role,
      Redis concurrency and same-origin HTTP/WebSocket startup.
- [ ] Clear all release notices/container base-image SBOMs and pin release image digests.
- [ ] Verify the user's actual LocalStack Student entitlement and commercial project-use terms.
- [ ] Verify the actual Deepgram credit balance, scopes and per-project concurrency limits.

Account-specific evidence is unavailable through this session's connected tools. Public
documentation does not establish the user's entitlement or remaining credit. No services,
subscriptions or infrastructure were purchased.

## Milestone 1 and browser foundation

- [x] Workspace provider records, encrypted keys, safe read contracts, account tests,
      credential rotation/revocation, audit records and agent binding.
- [x] HTTPS endpoint policy, deployment-admin host allowlist and public-IP pinning with TLS.
- [x] Encrypt tool auth and sensitive header values; provide idempotent legacy migration.
- [x] Validate cookie/bearer, origin, current workspace/role, ticket expiry, one-use admission
      and transport before accepting runtime WebSockets. Do not use ticket query strings.
- [x] Scope background browser-runtime work and ORM joins/aliases/bulk writes; reject
      cross-workspace inserts and resource workspace reassignment.
- [x] Real PostgreSQL isolation tests under `oneone_app`, without schema-creation permission.
- [x] Atomic shared Redis limits; production fails closed on missing/unavailable Redis.
- [x] Transactional public account/workspace/auth-session creation and full UUID resource IDs.
- [x] Incremental SSE/tool assembly, shared knowledge/tool/guardrail execution, PCM16
      Nova-3/Flux transport, bounded queues/timeouts/input rate and interruption controls.
- [x] Deterministic speech conversation, knowledge citations, tool execution and persisted
      session results; real HTTP/WebSocket proxy handshake tested.
- [ ] Browser visual/microphone journey. Earlier checkpoints could not exercise this;
      check current browser availability before the next acceptance run.
- [ ] Real bounded English/Hindi conversation, code-switching/noise and interruption timing.
- [x] Workspace-owned Twilio accounts (create/list/rename/test/rotate/revoke) with encrypted
      credentials, number ownership verified through the Twilio REST API, signature-verified
      inbound/status callbacks, deduplicated deliveries and an absorbing call state machine.
- [ ] Full audit of all legacy carrier/media/storage paths. Carrier media remains a disabled
      pilot path and is not covered by browser-ticket certification.

Compose runs a private voice-worker pool. The gateway authenticates browser audio and
relays bounded frames to an assigned worker. Pipecat 1.14 orchestrates finalized
transcription/runtime-event turns with streaming Deepgram adapters. Redis coordinates
capacity and renewable ownership, and persisted generations fence late writes.
Immutable publication and session configuration pinning are implemented. The
Versions screen separates restorable draft snapshots from published releases. Live sessions
require publication; previews freeze their starting draft. Credentials remain revocable
references rather than secret copies. This does not complete licensing or calling acceptance.

Scripted text evaluations now use the same pinned session execution path, with draft or
published targets, persisted release/configuration identity, per-turn evidence and assertions.
Business tools use explicit fixtures and lifecycle webhooks are suppressed during evaluation.
Text timing excludes speech. Pipecat audio/RTVI integration, judges and simulated callers
remain future work; see [evaluation details](EVALUATION_DESIGN.md).

## Validated workflow transitions

Agent workflows now have a typed, versioned contract. `schema_version` 1 keeps the original
turn-by-turn guidance behaviour; version 2 adds explicit step completion, deterministic
branches, current-turn tool evidence, bounded cycles and transition evidence. The editor
saves version 2, exposes conditions/completion/branches/tool selection, and surfaces
validation issues. Drafts remain editable while structural errors exist; publication and
session admission reject any `error` issue.

Conditions are data only (`caller_text`, `tool_result`, `always`), with typed literal
comparisons and dotted result paths. No arbitrary code or expression evaluation is accepted.
Tool conditions inspect only the matching current-turn execution/result. Edges sort by
priority, then conditioned edges before a fallback, then declaration order. Bounds are 25
automatic transitions per turn, 200 transitions per session, 50 retained evidence entries
and 100 visited nodes.

The runtime persists `workflow_state` only after a successful, unblocked turn. Provider
errors, cancellation and input/output guardrail blocking preserve the prior step so the
caller can retry. A successful `end_call` still ends the session. Runtime replies, session
reads and evaluation turn evidence expose the same bounded state, including transition
history, waiting reasons and limit diagnostics.

Deterministic workflow, migration and frontend checks passed at their recorded checkpoints.
The subsequent voice-worker checkpoint ran the full backend suite with local PostgreSQL
and Redis. The consolidated migration chain and full integration suite must be checked
again after the parallel merges. Real speech and carrier acceptance remain open.

## Installation diagnostics (partial)

A local operator command now diagnoses an installation and produces a redacted support
archive:

```powershell
docker compose exec backend python -m app.diagnostics check
docker compose exec backend python -m app.diagnostics check --json
docker compose exec backend python -m app.diagnostics bundle --output-dir /tmp/oneone-support
```

It reports application/build identity, schema/Alembic compatibility, bounded database and
Redis connectivity, configured knowledge-storage accessibility, voice-worker registered
capacity/draining/heartbeat freshness, knowledge queue and durable-job lease health,
required service-secret presence, and ownership-timing/capacity consistency. Each check has
a stable identifier, status (`healthy`/`failed`/`unavailable`/`unconfigured`), duration,
dependency list, and remediation where applicable. Checks are read-only and time-bounded;
one failed dependency does not remove other results. External provider connectivity is a
separate, opt-in DNS/TCP-only probe; there are no authenticated or paid requests.

The support archive uses an explicit field allowlist and a manifest describing format,
sections, tool version, collection time, limits, and omitted information. It excludes
provider credentials, session/activation tokens, signing keys, database/Redis connection
strings, customer prompts/transcripts/recordings, uploaded sources, raw environment dumps,
and unstructured logs. Optional logs must be bounded structured JSONL. See
[installation diagnostics](DIAGNOSTICS.md). This completes the initial diagnostic slice
of Milestone 4. Its health checks need extension as the new index and licensing components
are integrated.

## Encrypted local backup and restoration

`python -m app.backup` and the Compose `backup` profile provide encrypted archive creation,
verification, safe inspection, retention and restoration to a fresh PostgreSQL target.
Archives contain a PostgreSQL custom dump, filesystem knowledge storage, the application
encryption key and selected configuration. The implementation uses age through `pyrage`,
authenticates artifacts and quarantines the original runtime/document-job/index-build-job/call/campaign
in-flight states on restore. A disposable PostgreSQL restore exercise verified login,
published releases, retrieval, stored files, provider credential decryption, preserved
installation identity/entitlement/clock state and index-build quarantine.

The integration-hardening slice added: capture-time installation identity with a
post-dump race check; an authenticated manifest identity/clock/entitlement section; a
restore identity-binding check that refuses a different target identity before any
destructive step (or performs an explicit replacement with `--allow-identity-change`);
document **and** index-build job counts in preflight; and quarantine of captured index jobs
and half-built versions while preserving ready versions, the active pointer and
release/session references.

Remaining integration work includes off-host S3 delivery and cloud restore acceptance.
Provider-side recording URLs remain backed up as database data. Captured recording
media on the default filesystem backend lives inside the private storage tree and
is included in the encrypted archive. Automated off-host S3 delivery, scheduling
and AWS restore acceptance remain open. See [backup and restoration](BACKUP_RESTORE.md).

## Versioned knowledge indexes and local embeddings

Document jobs now install the mutable draft index and request a separate workspace index build.
`knowledge_index_versions` are immutable once ready and contain a full copy of the document
metadata, chunk text and vectors. Activation only moves the workspace pointer after the source
generation and every copied document revision/content hash still match, so readers see either
the previous ready version or the new one, never a partial build. Failed or stale builds clear
their own rows and leave the previous active version serving retrieval. One serialized build
job per workspace coalesces rapid document changes; duplicate delivery, expired leases and
worker death are recovered through the existing durable job pattern.

Releases, preview/live sessions and evaluations store `knowledge_index_version_id`. New
snapshots use schema 2 and reference the ready version instead of embedding a copy of every
chunk/vector. Existing schema-1 releases and sessions keep their inline snapshots indefinitely.
A publish or new preview uses the live draft only when no versioning exists yet; once a workspace
has index state, publication requires a fresh ready version, while previews may freeze the live
draft during a stale/failed rebuild.

The local provider runs `Xenova/multilingual-e5-base` revision
`1ec9243030a27d1a115d5c340572074c125b58b2` (`onnx/model_quantized.onnx`, 278,647,662 bytes,
SHA-256 `df7a9a29…fac94`) on CPU with `query:`/`passage:` prefixes, mean pooling, L2
normalization and 768 dimensions. The upstream `intfloat/multilingual-e5-base` revision is
`d128750597153bb5987e10b1c3493a34e5a4502a`; license is MIT. Endpoint and lexical-only modes
remain supported, and each index records the provider, logical model, revision, artifact hash,
dimensions, prefixes, pooling/normalization and chunking configuration. Querying a ready
version with an incompatible configured model raises an explicit mismatch error.

Measured on an AMD Ryzen 5 4600H (6 cores/12 threads) Windows development host: cold load with
artifact verification took 7.6–8.1 s and approximately 645–667 MiB RSS. The final reproducible
`scripts/check_local_embeddings.py` run loaded with verification in 4.223 s (warm OS cache), used
669.1 MiB RSS after load and 676.6 MiB after indexing, indexed four English/Hindi documents in
0.755 s and built the version in 0.228 s. Pinned retrieval returned the correct top-1 document for
all four queries at 25.68–29.85 ms per query; an earlier run measured roughly 46–61 ms per query,
and the first query in an even earlier run took 365 ms. The ready version held 4 documents, 4
chunks and 114 tokens with 768-dimensional unit-norm vectors. These are single-host measurements,
not production sizing or latency guarantees.

## Remaining release gates

| Milestone | Required work still outstanding |
| --- | --- |
| 2 — Execution | Core execution, local CPU e5 and immutable knowledge-index references are implemented. Remaining work covers release-host verification, real browser voice, English/Hindi speech and provider-failure qualification, latency and the two-hour ten-call soak. Audio evaluations remain future work beyond the implemented scripted text evaluator. |
| 3 — Calling | Twilio Media Streams, transfer, durable campaigns and consent-gated private recordings are merged. Tests cover the default 15-minute session deadline and shared capacity limits. Remaining: live carrier behavior and recording capture, S3 acceptance, end-to-end capacity measurement and the Exotel adapter for domestic India. |
| 4 — Installation | Local diagnostics/support bundles, manual encrypted local backup/restore, voice-worker draining, protected first-owner setup and the guided `/setup` wizard (HTTPS + pass admission, published-release readiness, verified number routing, observed inbound call) are implemented. Remaining work covers cross-feature restore correctness, automated off-host backups/retention, signed versioned images, an idempotent image-based installer, CloudFormation, private S3/instance roles, schema-aware upgrades/recovery and independent customer installation/restore exercises. |
| 5 — Access passes | Implemented: a separately deployed licensing service with an independent database and private Ed25519 signing key; administrative CLI/API pilot issuance with hashed activation tokens; installation-bound, locally verified 7/30-day entitlements; transactional activation/renewal with replay, installation-mismatch, revocation and concurrency handling; key rotation through key ids and a public verification-key set; monotonic clock observation and backward-clock detection; installation identity rotation and documented recovery; explicit labeled development mode; runtime admission and expiry enforcement across preview/API/public/inbound/outbound paths with active-call continuity and campaign pause/resume; migration up/down/up on SQLite and PostgreSQL; and a real-process end-to-end smoke test. Pending: checkout/payment and receipts. |

Live checkout requires merchant eligibility, selected gateway and owner-approved prices.
Administrative pilot issuance precedes it. A credible paid-pilot commitment with written
acceptance criteria is required before storefront/broad-release work. No per-minute platform
billing, GPU deployment, source distribution, white-labeling, additional clouds or channels
is part of this first product.

## Next implementation sequence

### 1. Verify and integrate the combined baseline

- [x] Run backend and licensing suites, frontend type checking and the production build
  for the recordings review checkpoint.
- [x] Verify the customer migration chain through `d4a8c2e6f1b9`, including the
  PostgreSQL runtime role and real Redis/Celery recording jobs. See the verification record
  for the SQLite and PostgreSQL checks.
- [ ] Repeat acceptance against the release images and deployment environment.
- [x] Re-run the knowledge-worker, voice-worker, licensing and backup/restore process harnesses
  against this combined schema. On 2026-11-15 the disposable PostgreSQL/Redis services,
  restricted-role integration tests, the Linux knowledge-worker harness and the two-worker
  voice harness passed on Docker/WSL2; the harness runs also fixed a PostgreSQL index-job
  insert-order bug. Prior branch counts describe different snapshots.
- [x] Extend backup preflight/quarantine to index-build jobs and verify pinned index
  references, installation identity, entitlement and clock observation after restoration.
  Interrupted work is never replayed automatically; an operator explicitly rebuilds.
- [x] Make the installation administrator boundary explicit and fail closed in production.
  License administration is now a deployment-wide email allowlist, independent of workspace
  ownership; an empty configuration returns `503 admin_unconfigured` in production.

Gate is a reproducible combined baseline, tenant isolation, and successful restoration of
all newly merged durable state.

### 2. Enforce access-pass admission and expiry — implemented

- [x] The existing local entitlement evaluator gates new preview/API execution, public web
  sessions, scripted evaluations, inbound AI routing and every outbound dispatch. Admission
  uses only local verification, so a licensing-service outage does not change decisions.
- [x] Already-admitted sessions and calls continue through expiry but are bounded by an
  absolute session deadline persisted at admission (`ONEONE_RUNTIME_SESSION_MAX_SECONDS`,
  enforced in turns, tickets, socket admission and workers; reconnects keep it). Admission
  evidence is stored on admitted sessions and on admitted individual, campaign and inbound
  calls. Login, data, recordings, export, renewal and management stay available; expired
  inbound calls use the configured human destination or spoken fallback.
- [x] Campaign dispatch pauses with `pause_reason="license"` and stays blocked until an
  explicit authorized resume; consent, DNC, window, capacity and license are rechecked.
  Customer provider/carrier charges continue independently.
- [x] Deterministic coverage includes expiry boundaries, malformed/mismatched/release-
  ineligible entitlements, clock anomaly, outage, retries/reconnects, concurrent campaign
  dispatch, active-session continuity, post-expiry management, restricted-role PostgreSQL
  persistence and migration round trips.

Gate is consistent expiry behavior across every admission path with active-call continuity.
Durable campaign workers recheck license admission before each dial; the first denial pauses
the campaign with `pause_reason="license"` and blocks pending work until an explicit
authorized resume.

### 3. Production Twilio media and call controls — implemented, real-carrier qualification pending

- [x] Bind authenticated carrier media to the verified account, call, workspace, number,
  runtime session, pinned release and ownership generation. A short-lived
  (`ONEONE_TELEPHONY_MEDIA_TOKEN_TTL_SECONDS`, default 120 s), HMAC-SHA256-signed,
  single-use token is carried only in the `<Connect><Stream>` `customParameters`;
  no carrier account credentials or reusable service secret appears in the URL or the
  browser. Signed TwiML/callback signatures and event dedupe are unchanged.
- [x] Route carrier audio through the dedicated worker pool via
  `voice_gateway.relay_voice_session`, reusing assignment, ownership fencing,
  generation floors, workspace (default 2) and installation (default 10) capacity,
  cancellation and finalization. With workers disabled the same stream runs through
  the single-process Deepgram path. Twilio μ-law 8 kHz is converted to mono PCM16 at
  the pipeline rate, sliced into 20 ms μ-law chunks, mapped to `clear` on
  interruption and `mark` on playback start; DTMF is typed, bounded
  (`MAX_DTMF_DIGITS=32`, `0-9*#ABCD`) and recorded to the conversation transcript.
- [x] Preserve license admission across setup: the session is created (and admission
  evidence persisted) once, at call setup. Media validation never calls
  `start_session`, never re-evaluates entitlement, and never resets the absolute
  session deadline. Sessions without persisted admission evidence are rejected unless
  `ONEONE_LICENSE_DEV_MODE` is enabled; calls whose session has ended, whose call is
  terminal, or whose deadline passed are rejected explicitly.
- [x] Inbound and individual outbound execution create exactly one runtime
  conversation per admitted call with the published release, knowledge version and
  tools pinned. Outbound Twilio TwiML defaults to the built-in
  `/api/v1/telephony/twilio/voice` endpoint (a configured
  `ONEONE_TELEPHONY_VOICE_URL` still overrides); callback-before-dial races and
  duplicate deliveries continue through the existing dedupe/ambiguity machinery.
  Expired or unavailable inbound routing uses the configured human destination, then
  the spoken fallback.
- [x] Interruption clears queued Twilio playback (`clear`), DTMF is supported with a
  documented bounded interface, silent calls disconnect after
  `ONEONE_TELEPHONY_SILENCE_TIMEOUT_SECONDS` (default 30 s; 0 disables), and human
  transfer uses the carrier call update with a spoken fallback. Transfer outcomes are
  persisted without raw carrier responses.
- [x] Enforce the original absolute session deadline across setup, reconnects, workers
  and carrier media. Transport and ownership are released when the deadline passes.
- [x] Cleanup covers caller disconnect, carrier `stop`/error, provider failure, worker
  death, gateway loss, expired ownership, Redis/database outages and slow consumers:
  the adapter closes the socket, the call is finalized once, the runtime session is
  ended once, committed transcripts and workflow state are preserved, and a
  definitively rejected outbound dial ends its admitted session. Ambiguous dials keep
  the session for a possible late media connection and are never redialed.
- [x] Deterministic transport coverage (24 tests in `backend/tests/test_carrier_media.py`)
  exercises token issue/verify/tamper/expiry/single-use, all target bindings,
  cross-workspace and replay rejection, TwiML, codec, websocket audio in/out,
  interruption, DTMF bounds, silence, transfer success/failure, relay failure
  finalization, pinned-release conversation with knowledge/tool/workflow execution,
  license expiry between setup and media, and shared workspace/installation capacity.
- [ ] Real Twilio qualification (inbound support and individual outbound audio,
  interruption, DTMF, silence, transfer, disconnect) requires a separately agreed
  capped budget and credentials; it has not been run.
- [ ] Exotel and checkout remain in later milestones. Durable campaign dispatch and
  private recordings are implemented in sequence 4.

Gate is repeatable real inbound/outbound calling with safe media authorization and cleanup.
Deterministic transport tests pass; the real-carrier gate is outstanding.

### 4. Deliver durable campaigns and private recordings

Durable dispatch and private recordings are merged.

- [x] Dispatch runs through durable request, job and attempt rows with explicit
  campaign/contact/call relationships. `queued -> claimed -> dialing -> accepted ->
  terminal`, plus `cancelled`, `blocked` and absorbing `ambiguous`, are documented in
  `app/campaign_dispatch.py`. Partial unique indexes allow only one active job and one
  active attempt per contact.
- [x] Job creation and broker publication are separate: the transaction commits the
  request and jobs, then a best-effort wake-up carries only job/workspace ids. Recovery
  republishes queued work and reclaims expired claims.
- [x] Start/run/dial/resume are idempotent by workspace + campaign + action +
  `Idempotency-Key`; matching replays return the stored response, mismatched payloads
  return `409`, and request rows have bounded retention. Duplicate broker delivery is a
  no-op after the first claim.
- [x] Consent evidence stores source, timestamp and actor; withdrawal blocks. Legacy
  `consent_confirmed` rows are backfilled with an explicit legacy source and timestamp,
  and contact-level evidence overrides the campaign fallback.
- [x] Every dial rechecks campaign status, consent, withdrawal, DNC, destination
  permissions, calling window/timezone, attempt limits, retry delay, license and shared
  workspace/installation capacity.
- [x] Capacity is reserved atomically before the call row and promoted into the admitted
  runtime session without double counting. Pending/ringing calls count toward the same
  browser/carrier limits; expiry, rejection, cancellation and callback races release or
  extend the reservation explicitly.
- [x] The shared `app/outbound_calls.py` path is used by individual and campaign dials:
  pinned release, one runtime conversation, admission evidence, absolute deadline,
  media authorization and cleanup are unchanged.
- [x] Pause/cancellation cancels `queued`/`claimed` work and invalidates claims.
  `dialing` is the documented in-flight boundary; a committed call row is never treated
  as proof that the carrier request was sent.
- [x] License expiry persists `pause_reason="license"` and blocks pending work. Renewal
  requires an explicit authorized resume followed by fresh eligibility checks.
- [x] Retries are scheduled from persisted outcomes and attempt history. Ambiguous
  attempts are preserved and never retried automatically. Operator reconciliation
  supports `no_call`, `call_placed` and `cancelled`.
- [x] `campaign-worker` and `campaign-recovery` run in Compose with private management
  access, graceful shutdown, health checks and bounded processing.
- [x] Diagnostics `CAMPAIGN-001`, backup preflight/quarantine, retention and tenant
  isolation cover the new records. Restored jobs require explicit review and resume.
- [x] The campaign UI/client shows queued work, progress, pause reasons, attempts,
  uncertainty and actionable failures, with a manager reconciliation action.
- [x] Disclosure/consent-gated capture, private playback, download, export, durable
  deletion and retention are merged in PR #13
  (workspace policy snapshot, typed append-only consent evidence, durable
  start/retrieve/delete jobs, private filesystem/S3 storage, `RECORDING-001`
  diagnostic, and the call-recording UI). On the default filesystem backend the
  media lives inside the knowledge storage tree, so the existing backup archive
  covers it.
- [ ] Qualify campaign dispatch against a real Twilio account. Deterministic tests and a
  Linux worker/recovery harness pass, but real carrier timing, billing and callback
  ordering require the separately agreed capped budget and credentials.
- [x] Verify recording workers with restricted-role PostgreSQL and Redis. Validate
  Compose configuration, migration round trips and encrypted backup/restore in documented checks.
- [ ] Exercise recording capture and media retrieval against real Twilio and private
  S3 under the approved qualification budget. LocalStack can supplement AWS testing.

The release gate requires zero duplicate dispatch in failure tests and successful
live consent and recording lifecycle checks.

### 5. Package installation and operational recovery

- Build protected, single-use first-owner setup. Guide the installation administrator
  through HTTPS, activation, provider connections, number routing and a diagnostic call.
  Retain public signup.
- Deliver signed versioned Linux x86-64 images, an image-based Compose installer and AWS
  CloudFormation. Measure final CPU/RAM sizing on the proposed host.
- Complete private S3/instance-role access, encrypted off-host backup scheduling/retention,
  tested restore, pre-upgrade backups, draining, migrations and schema-aware recovery.
- Exercise fresh installation, upgrade and restore with an independent technical user.

Gate is a documented customer handoff completed without developer edits.

### 6. Complete qualification and commercial readiness

- Run the English/Hindi speech scenarios, interruption/provider-failure tests and two-hour
  mixed-call soak. Publish measured limits against the acceptance targets below.
- Clear release-image/model/dependency redistribution obligations and verify actual account
  entitlements. Agree a capped budget before real AWS/carrier acceptance.
- Define pilot acceptance criteria and support scope. Add verified-payment issuance,
  receipts and live checkout after merchant/gateway/price and paid-pilot gates are satisfied.

Speech qualification can start alongside the integration work. Installer and carrier work
can proceed in isolated branches once their shared contracts are agreed.

## Developer API, webhooks and documentation

The scoped API and installed `/developers` hub merged in [PR #15](https://github.com/Kaif74/oneonelabs/pull/15).
Scoped keys already cover agents, workflows, procedures, guardrails, tools, existing provider
connection bindings, scripted tests, publishing and webhook subscriptions. The durable webhook
queue, worker and recovery loop merged in [PR #16](https://github.com/Kaif74/oneonelabs/pull/16).
The installed Docs navigation and reference merged in [PR #17](https://github.com/Kaif74/oneonelabs/pull/17).
Production lifecycle producers, test deliveries and replay use the durable queue.

### 1. Make OneOne Labs docs the in-product destination

- [x] Point the global **Docs** button to the installed `/developers` hub.
  Route the agent overview, function calling and both knowledge/RAG links to their matching
  OneOne guides. Route the Voices **Provider settings** action to the actual settings page
  and provide a separate link to the OneOne voice setup guide where useful. Pipecat links
  can appear as explicitly labeled upstream references in relevant guides.
- [x] Expand `/developers` into the canonical, version-matched docs home for self-hosted
  installs. Cover the browser setup path, scoped keys and presets, the coding-agent quickstart,
  agents and release publication, workflows, tools, procedures, guardrails, knowledge,
  tests, provider/voice setup, campaigns, calls, recordings and webhooks. Identify each
  capability that requires the console and each API operation planned for a later release.
- [x] Provide a browsable operation reference generated from installed `/api/v1/openapi.json`,
  with scopes, request and response schemas, errors and runnable examples. Include concise
  curl and Python examples that use the installation's base URL and credentials supplied via
  environment variables. Keep `/llms.txt`, the README and Settings links aligned with the
  installed guides. Make documented examples exercise the real API with deterministic adapters.

### 2. Switch lifecycle delivery to the durable queue

- [x] Enqueue conversation start/end, tool success/failure, channel creation and campaign
  completion in the transaction that records each event. Publish the worker wake-up after
  commit. Use stable event IDs and keep evaluation traffic suppressed. Preserve subscription
  and payload contracts through the cutover and remove inline lifecycle sending after parity.
- [x] Wire test deliveries, status, paginated delivery and attempt history, and audited replay
  to the durable records. Preserve access to historical inline deliveries. Scope reads and
  replay to the workspace and endpoint, make replay requests idempotent, and keep restored
  jobs blocked until explicit review. Document test-delivery response changes if needed.
- [x] Document supported events and example payloads, signing the raw body, timestamp
  verification, stable delivery/event IDs, at-least-once delivery, receiver deduplication,
  retryable failures, and the behavior of retries and operator replay. Document how to
  inspect delivery failures without revealing credentials or raw receiver responses.

### 3. Expand scoped API coverage in order of use

- [x] Expose knowledge document upload and status, index build and job polling, search, and
  agent binding with explicit read/write permissions. Document when an index becomes usable by
  a published release.
- [x] Add read-only analytics with documented filters and pagination wherever the data is
  paginated. Add campaign read/configuration scopes separately from dispatch/resume. Route
  dispatch through the existing idempotent worker flow, which rechecks consent, DNC, calling
  windows, destination permissions, capacity and licensing.
- [ ] Keep key management, provider credentials, carrier account/number setup, webhook signing
  secrets, direct live dialing, recording media/exports and installation administration
  interactive-only. Update the generated reference and [coverage inventory](DEVELOPER_API_COVERAGE.md)
  with each scope change.

The gate is a browser journey from **Docs** to a OneOne guide and from **Settings → Developers**
to key creation, plus a coding-agent run that creates and tests an agent and publishes it only
with the required scope. Verify contextual links, OpenAPI and example consistency, tenant and
scope denial, and a signed webhook lifecycle from transaction to worker to receiver. Include
rollback, duplicate events, broker outage, worker recovery, history and replay tests on
restricted-role PostgreSQL with Redis and a loopback receiver.

## Acceptance checklist

- [ ] All deterministic tests, PostgreSQL migration/role checks, frontend types/build and
      installed/container artifact inventories pass for the exact release revision.
- [ ] Browser journeys cover setup, connection, publication, preview/calls, campaigns,
      recordings, activation, expiry and renewal.
- [ ] English/Hindi reference scenarios include noise, corrections, code-switching, silence,
      tool failures, provider throttling and interruption; ≥95% completion on the agreed set.
- [ ] Replayed/out-of-order carrier callbacks, worker crashes, Redis/database/storage outages
      cause no tenant leakage or duplicate campaign dispatch.
- [ ] p95 end-of-speech to first audio ≤2 seconds on non-tool turns; interruption-to-stop
      ≤300 ms. Publish measured limits and failures, including guardrail buffering overhead.
- [ ] Two-hour mixed-call soak at the proposed certified concurrency; defaults of two
      concurrent calls per workspace and a proposed installation cap of ten tested end to end.
- [ ] Fresh install, upgrade, backup restoration and independent customer handoff pass.
- [ ] LocalStack tests are supplemented by bounded actual AWS/carrier acceptance under a
      separately agreed spending cap. Emulator success does not certify AWS networking/IAM.
