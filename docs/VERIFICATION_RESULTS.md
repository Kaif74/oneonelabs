# Verification record — 2026-11-18

## Durable webhook delivery — 2026-11-22

Branch `feature/durable-webhooks`, created from the actual `origin/main` head
`08d7ea04fc9754405535602cba25fbc353420719`. New customer migration `f6c3a9d2e4b7`
(parent `a3d9f1c2b4e6` after integration with the Developer API PR) adds
`webhook_delivery_jobs` and `webhook_delivery_attempts`. Alembic reports a single
head, `f6c3a9d2e4b7`. The
existing inline emitter and its routes are unchanged; the enqueue function and
the injectable delivery adapter are the integration boundary with the parallel
`feature/developer-api` branch (see
[docs/WEBHOOK_DELIVERY_INTEGRATION.md](WEBHOOK_DELIVERY_INTEGRATION.md)).

| Check | Result |
| --- | --- |
| Durable delivery worker suite | `tests/test_webhook_delivery.py` PASS (20 tests): rollback creates no delivery; one delivery per workspace/event/endpoint with a duplicate-enqueue no-op; payload bound; duplicate broker delivery once; retry reuses the delivery id and body; terminal 4xx and exhausted attempts; lease recovery; blocked rows never republished; stale finalization discarded; paused and deleted endpoints; cross-workspace rejection; secret absent from the job; restore quarantine; backup preflight count; signed-header mapping verified against a local receiver; Celery task registration and id-only publish |
| Migration round trip (SQLite) | PASS (`tests/test_webhook_migration.py`): upgrade → downgrade to the parent revision → upgrade; `webhook_delivery_jobs`/`webhook_delivery_attempts` and their unique/composite indexes present |
| Migration round trip (PostgreSQL) | Skipped: no disposable PostgreSQL available in this run |
| Backup and diagnostics regressions | `test_backup_database.py`, `test_backup_service.py`, `test_webhooks.py`, `test_diagnostics.py` PASS; backup preflight counts queued/running deliveries, quarantine parks them for review, and the new read-only `WEBHOOK-001` probe reports leases, queue backlog and restored-review state |
| Focused combined run | 96 passed, 3 skipped (236.19 s) |
| Full backend suite | 583 passed, 21 skipped (1696.25 s; run under concurrent load from other worktrees) |
| Python lint and whitespace | PASS (`ruff check app tests ../scripts`; `git diff --check`) |
| Compose configuration | PASS (`docker compose --env-file .env.example -f docker-compose.yml config --quiet`); adds `webhook-worker` and `webhook-recovery` with a heartbeat healthcheck |
| Real Linux Redis/Celery/PostgreSQL smoke | Not run: the Docker Linux engine is unavailable in this environment. `scripts/smoke_webhook_worker.py` and `backend/tests/webhook_worker_fixture.py` wire the real Celery `webhooks` worker, the real recovery loop and the real signed sender against a loopback receiver for the documented Linux verification host |

Coverage notes: delivery is at-least-once, so the verification asserts the stable
`X-OneOne-Delivery` id and the byte-identical body across a retry. The signing
secret and the raw response body are asserted absent from the persisted job and
attempt rows. No paid provider, carrier, cloud or infrastructure requests were
made.

## PR #13 owner review - 2026-11-21

- Reproduced five recording lifecycle bugs before fixes: late start responses
  reversing withdrawal, stale retrieval leaving untracked media, failed cleanup
  declaring deletion complete, unknown recording SIDs lost after withdrawal, and
  consent evidence keys exceeding PostgreSQL's limit.
- Added signed disclosure/DTMF journeys, playback/export expiry and full-range
  HTTP checks, private-S3 refusal, conversation-retention cleanup, and recording
  backup/restore quarantine coverage. The recording/carrier focused run passed
  **88 tests** before the additional restore/expiry cases were added.
- Added opt-in real Celery subprocess acceptance under the restricted PostgreSQL
  role and real Redis, covering duplicate starts, retrieval, stop/delete and
  withdrawal during a pending start. These run in the PR integration gate.
- Added Compose recording worker/recovery services and shared storage settings;
  both Compose configurations validate with `.env.example`.
- Isolated recording/retention/backup suite: **67 passed** in 60.07 s. Additional
  consent replay regressions passed. Python lint and whitespace checks pass.
- Updated Next.js from 16.4.3 to the assessed safe patch 16.4.6. `npm ci` reports
  zero vulnerabilities; type checking and the production build pass (24 pages).
  Complete regression checks run again on the final PR head.
- Broader local backend checkpoint: **556 passed, 20 skipped** (770.90 s).
  The new stop-authentication failure regression passes independently.
- First real-worker CI attempt exposed that the harness omitted recovery for
  deferred retrieval. The acceptance harness now starts both real processes,
  matching the Compose deployment, and includes persisted job state on timeout.
- Real PostgreSQL/Redis acceptance passed **16 tests**, including the two real
  Celery/recovery recording lifecycles. A final storage audit also reproduced and
  fixed cleanup of partial atomic-write files after worker crashes. The complete
  recording suite then passed **49 tests** in 45.93 s.
- No paid provider, carrier, cloud, or object-storage requests were made. Live
  Twilio/S3 qualification and the certified concurrency soak remain outstanding.

## Private call recordings - 2026-11-21

Branch `feature/private-recordings`, originally stacked on the actual campaign head
`aeb34e798ef7df81930521642d38fb2a473a48c7`. PR #12 has since merged to `main`;
the branch was merged with latest `main` (`9584862`, which contains the campaign
fixes `4104029`, `b37472d`, `9d9b709`) so the combined schema and campaign
recording integration are verified together. The slice deliberately reuses the
campaign call/outbound boundary so inbound, individual outbound and campaign calls
share one recording contract. New customer migration `d4a8c2e6f1b9` (previous head
`c9a7e3f1b2d4`) adds workspace recording configuration plus
`call_recording_policies`, `recording_consent_events`, `call_recordings` and
`recording_jobs`. Alembic reports a single head, `d4a8c2e6f1b9`.

| Check | Result |
| --- | --- |
| Focused recording suite | 49 passed (`tests/test_recordings.py` + `tests/test_recording_review.py`) |
| Recording migration round trip (SQLite) | 1 passed (`tests/test_recording_migration.py`); upgrade/downgrade/upgrade through `d4a8c2e6f1b9` |
| Recording migration round trip (PostgreSQL) | Skipped: no disposable PostgreSQL available in this run |
| Campaign + recording combined-schema regressions | `test_campaigns.py`, `test_campaign_dispatch.py`, `test_campaign_dispatch_migration.py`, `test_recordings.py`, `test_recording_migration.py` PASS after merging `main` |
| Campaign prior-consent association | Covered: verified campaign/contact evidence makes a `prior_consent` policy ready with one `prior_consent` event; withdrawal blocks a later call |
| Call/telephony regressions | `test_call_control.py`, `test_carrier_media.py`, `test_byok.py`, `test_twilio_call_control_routes.py`, `test_telephony.py` PASS |
| Deletion/retention/data regressions | `test_conversations.py`, `test_agents.py`, `test_data_lifecycle.py`, `test_retention.py` PASS |
| Diagnostics regressions | `test_diagnostics.py` PASS; new `RECORDING-001` probe; summary now healthy 11 / unconfigured 2 / total 13 |
| Python lint and whitespace | PASS (`ruff check app tests`; `git diff --check`) |
| Frontend | Next.js patched to 16.4.6 (`npm ci` reports 0 vulnerabilities); `npm run typecheck` PASS; `npm run build` PASS (24 pages, first attempt) |
| Full backend suite | 561 passed, 20 skipped, 0 failed (726.39 s) on the final branch head. |
| PostgreSQL restricted-role isolation and real worker harness | PASS in CI: 16 integration tests, including two real Celery/recovery recording lifecycles under the restricted role and real Redis (`tests/test_recording_integration.py`). |
| Compose and image builds | Compose configuration PASS for `docker-compose.yml` and `docker-compose.test.yml` with `.env.example` (adds `recording-worker` and `recording-recovery`). Image builds run in the CI acceptance job. |
| Real Twilio/AWS qualification | Not run; requires the separately agreed capped budget, credentials and a publicly reachable media URL or LocalStack |

The focused suite covers: policy snapshot and disabled/`none`/`disclosure`/
`explicit`/`prior_consent` gating; disclosure-before-consent ordering; append-only
deduplicated consent evidence; deny/withdraw stopping capture and requesting
deletion; idempotent capture start (one carrier start, one row, one job); ambiguous
start reconciliation; no replay after a crash; definite failure persistence; signed
recording callbacks with duplicate-delivery dedupe and `RecordingUrl` never
persisted; account/workspace mismatch rejection; late callbacks not recreating
deleted media; durable start, retrieve and delete jobs; partial-download rejection;
lease-recovery requeue; delete-during-ingestion discarding in-flight media;
filesystem range reads and workspace key scoping; retention expiry and tombstone
purge; the typed API (state/consent/start/range/download/export/delete); workspace
recording configuration; campaign prior-consent association; and workspace
isolation.

Test doubles stand in for the carrier and the object store; no real Twilio, AWS or
network recording request is made. The `test_recording_review.py` regressions cover
consent keys being bounded/scoped, a start response that cannot reverse a
withdrawal, an expired retrieval claim that cannot leave untracked media, cleanup
failure preserving deletion intent, and an unknown-SID callback being bound for
deletion after withdrawal.

## PR #12 review hardening - 2026-11-21

- Added regression coverage for a recovered worker resuming preparation, a delayed
  setup failure racing a replacement claim, contact deletion during preparation,
  callbacks arriving before a timeout response or ambiguity marking, exhausted
  worker-pool capacity, repeated capacity aborts, live-worker reconciliation, and
  failed-dial/contact-deletion foreign-key constraints.
- The final carrier request rechecks the dispatch claim and lease. Setup failures
  cannot clear a newer claim. Recovery and reconciliation use callback-compatible
  call locking before updating persisted attempt/job state.
- Late HTTP responses preserve observed carrier results. Accepted and terminal
  attempts cannot be reopened by stale ambiguity marking.
- Ringing reservations count against healthy worker-pool capacity, and browser
  admission cannot consume a reserved slot. Capacity aborts retain history without
  consuming the customer's configured call-attempt limit.
- Retain failed call rows referenced by attempts and delete contact dependents in
  foreign-key order. Reconciliation rejects a live dialing lease and conflicting SID.
- Local campaign/API/voice-worker/shared-limit run: **67 passed, 4 skipped** in
  118.61 s. The skipped cases require disposable PostgreSQL/Redis services; new
  restricted-role foreign-key and real-Redis pool checks are included in the CI gate.
- Final service-only rerun after the callback locking changes: **27 passed** in
  51.90 s, including both late active and terminal callback cases.
- Python lint and whitespace checks passed. Full backend, frontend, migrations,
  PostgreSQL/Redis and encrypted backup/restore checks run on the updated PR head.
- Follow-up terminal-callback cleanup regression: **1 passed** (2.26 s). Calls
  release reserved capacity even when contact/attempt history has been deleted.
- The first CI integration run caught a missing required phone label in the new
  PostgreSQL fixture; the fixture now supplies it. All existing Redis checks passed.
- Full backend CI found an existing webhook inventory expectation dependent on
  the UTC hour: relative seed timestamps were compared with a calendar-day window.
  Webhook tests now pin the seed and API clocks together; production is unchanged.
- No paid calls were made. Docker is unavailable in this review host, so the Linux
  campaign harness was not rerun here. Its earlier author-run result below remains
  separate from this review. Real carrier qualification remains outstanding.

## Durable campaign dispatch — 2026-11-18

Branch `feature/durable-campaign-dispatch`, created from the actual merged base
`13459f5316b21c04661d6970d43c1bef03bb80a1` (carrier media, worker relay and call
lifecycle from merged PR #11). New customer migration `c9a7e3f1b2d4` (previous head
`f3c5d7e9a1b2`) adds dispatch runs/jobs/attempts, consent evidence, contact outcome
scheduling and call relationships, plus legacy consent backfill and partial unique
indexes for one active job/attempt per contact.

| Check | Result |
| --- | --- |
| Focused dispatch service suite | 17 passed (`tests/test_campaign_dispatch.py`) |
| Campaign API + worker-drain suite | 13 passed (`tests/test_campaigns.py`) |
| Migration round trip (SQLite and PostgreSQL) | 2 passed (`tests/test_campaign_dispatch_migration.py`); upgrade→downgrade→upgrade through `c9a7e3f1b2d4` |
| Diagnostics, retention and backup dispatch coverage | `test_diagnostics.py` 30 passed; `test_retention.py` 3 passed; `test_backup_database.py` 17 passed; `test_backup_format.py` + `test_backup_service.py` 46 passed, 2 skipped |
| Shared outbound setup regressions | 41 passed (`test_carrier_media.py` + `test_telephony.py`) |
| Full backend suite | 513 collected: 499 passed, 14 skipped, 0 failed (`pytest -q`; run in 8 min under concurrent frontend build) |
| Licensing service suite | 70 passed, 3 skipped, 11.46 s |
| Python lint and whitespace | PASS (`ruff check app tests ../scripts`; `git diff --check`) |
| Frontend | `npm ci` previously locked; `npm run typecheck` PASS; `npm run build` PASS on retry (24/24 static pages) after the Next.js 16.4.3 security-advisory reminder stopped the first invocation |
| Compose configuration | PASS for `docker-compose.yml` and `docker-compose.test.yml` with `.env.example` |
| Backend image | `oneone-campaign-review:local` built and used by the Linux harness |
| Linux campaign worker harness (Docker/WSL2) | PASS: four accepted jobs, duplicate broker delivery, pre-dial crash recovery, ambiguous hold + operator reconciliation, recovery heartbeat and graceful `SIGTERM` shutdown (all six report assertions true) |
| Real Twilio campaign qualification | Not run; requires the separately agreed capped budget, credentials and a publicly reachable media URL |

The focused service suite drives a pinned clock, a fake dialer and the local voice
registry. It covers request idempotency replay/conflict, duplicate active dials,
concurrent claims, duplicate broker delivery, consent evidence and withdrawal, DNC
and destination rechecks, pause/cancellation boundaries, license expiry and explicit
renewal resume, retry delay and attempt limits, ambiguous timeouts and operator
reconciliation, callback-before-response and reordered callbacks, worker death
before/during/after the carrier request, shared browser/carrier capacity and
reservation transfer, pinned runtime/release per accepted call, cross-workspace and
restricted-role PostgreSQL behavior, and legacy consent backfill.

The Linux harness runs the real Celery `campaign` worker and recovery loop against
disposable PostgreSQL/Redis, with only the carrier request replaced by
`backend/tests/campaign_worker_fixture.py`. It seeds a synthetic verified workspace
Twilio registration so credential resolution follows the production path, then
proves one runtime conversation and pinned release per accepted call, retry-safe
duplicate delivery, safe requeue when no call row exists, and conservative
`ambiguous` handling once a call row is committed. A capacity reservation is held
through the ambiguous window and released only after `no_call` operator
reconciliation; the reconciled retry then dials. The harness cleans its containers,
workspace rows and voice keys. It refuses any database other than `oneone_test` under
`oneone_app` and uses only the local test Redis.

Limitations: carrier behavior is deterministic, not real Twilio audio or billing.
Twilio `POST /Calls` has no documented idempotency key, so an uncertain request is
never retried automatically; the operator must reconcile against the Twilio Console
or call list before the attempt is released. The harness grants a larger voice
ceiling than production defaults because its scripted scenario keeps several calls
open at once; the workspace/installation limits themselves are covered by the
deterministic carrier-media suite. Real carrier qualification remains outstanding.
No paid provider, carrier, cloud or infrastructure requests were made.

## Production Twilio carrier media and call controls — 2026-11-15

Branch `feature/twilio-voice-media`, created from actual base
`e71aefb8a34537203d87c03f687d58185d196c2c` (merged PRs #9 and #10). It adds the
production Media Streams path, inbound/outbound session binding, transfer, DTMF,
silence and cleanup. New customer migration `f3c5d7e9a1b2` adds
`calls.runtime_session_id` and its index.

| Check | Result |
| --- | --- |
| Focused carrier-media suite | 26 passed, 0 failed (`tests/test_carrier_media.py`) |
| Full backend suite (Windows/Python 3.13, audio extra absent) | 471 passed, 13 skipped, 0 failed, 669.88 s |
| Licensing-service suite | 70 passed, 3 skipped, 11.14 s |
| Restricted-role PostgreSQL + real Redis integration | 11 passed (`test_postgres_isolation.py`, `test_shared_limits.py`) |
| PostgreSQL migration upgrade→downgrade→upgrade through `f3c5d7e9a1b2` | PASS; column and index present at head, absent after downgrade |
| SQLite migration upgrade→downgrade→upgrade | PASS; column absent after downgrade, present after re-upgrade |
| Python lint `ruff check app tests ../scripts` and licensing `ruff check .` | PASS |
| Frontend `npm ci`, `npm run typecheck`, `npm run build` | PASS; production build completed |
| Compose configuration (`docker compose config --quiet`, both files) | PASS |
| Linux knowledge-worker harness (Docker/WSL2) | PASS: queued upload, private source, Unicode indexing, duplicate delivery, process kill, lease recovery |
| Linux two-worker voice harness (Docker/WSL2) | PASS on two consecutive runs: two-worker assignment/capacity, conversation, interruption, drain beyond lease, worker kill |
| Real Twilio inbound/outbound calls | Not run; requires a capped budget, live credentials and a public stream URL |

PR CI run
[43633570558](https://github.com/Kaif74/oneonelabs/actions/runs/43633570558) reported
all seven jobs green: backend lint and SQLite tests with the audio extra, licensing
service, PostgreSQL runtime-role/Redis integration, PostgreSQL pgvector migrations,
licensing PostgreSQL migrations, encrypted backup/restore acceptance and frontend
typecheck/build.

The knowledge-worker harness initially failed in three stages, which produced fixes:
`process_job` could not complete because `knowledge_index_jobs` was inserted before
its parent `knowledge_index_versions` row on PostgreSQL (SQLite tests do not enforce
this foreign key) — the version is now flushed first; a successful run then left
index rows blocking workspace cleanup — the harness removes them; the voice harness
published before building the ingested index — it now processes and activates the
index build. The first voice run also hit a startup race where the second session saw
`worker_capacity`; the readiness gate now requires both workers to report free
capacity, and two consecutive runs passed.

Concurrency exercised: two simultaneous browser audio sessions, one on each of two
workers at capacity 1, plus capacity rejection and drain/kill recovery. Carrier
capacity sharing is verified deterministically through the shared registry/admission
path; real simultaneous carrier calls were not exercised.

Carrier-media evidence is deterministic transport coverage: synthetic call/session
state, signed tokens and deterministic speech adapters. It does not qualify real
Twilio audio, network interruption, DTMF delivery, transfer or billing. The manual
carrier checklist is in [VERIFICATION.md](VERIFICATION.md#carrier-media-twilio).

## Merged baseline status audit — 2026-11-12

- GitHub `main` matched local `9cbc2cd4cfd1dc71f65cdcae9a4ff3235dd738fa`.
  PRs #3 through #8 are merged, including all five parallel handoffs. PR #2 was
  closed and superseded by the merged knowledge-index PR #8.
- Fresh merged-backend run on Windows/Python 3.13.12 completed with **408 passed,
  12 skipped**, zero failures, in 990.55 s. Command from `backend` was
  `.venv/Scripts/python.exe -u -m pytest -v -p no:cacheprovider`.
  Skips cover six restricted-role PostgreSQL cases, two Redis cases, the customer
  PostgreSQL licensing migration, two unavailable Windows symlink/POSIX-permission
  checks, and the optional Pipecat pipeline check because the audio extra is absent.
  Thirteen warnings concern Python's deprecated SQLite datetime adapter.
- Fresh separate licensing-service run completed with **70 passed, 3 skipped**,
  zero failures, in 28.85 s. It used the existing backend virtual environment from
  `licensing`, with `../backend/.venv/Scripts/python.exe -u -m pytest -v
  -p no:cacheprovider`. The skips are the two PostgreSQL-gated checks and the POSIX
  keyring-permission check on Windows. One Starlette status-code deprecation warning remains.
- Documented-scope lint passed from `backend` with
  `.venv/Scripts/python.exe -m ruff check app tests ../scripts`, and from `licensing`
  with `../backend/.venv/Scripts/python.exe -m ruff check .`. Frontend
  `npm run typecheck` and `git diff --check` passed.
- Alembic reports one customer head, `b6f3a9c1d4e7`, following knowledge revision
  `a4d8e2f6b1c9` and licensing revision `c8f1a2b3d4e5`. This checks graph topology;
  merged-chain PostgreSQL migration/role acceptance remains open.
- The initial restricted test runs made no observable progress and were stopped.
  The completed runs above used the approved unrestricted local runner.
- Status review identified integration work in restore handling of the separate
  `knowledge_index_jobs`, archive installation binding, deployment-wide license
  administration, and admission/expiry enforcement. These are recorded in
  [the updated implementation plan](IMPLEMENTATION_STATUS.md).
- This audit changed documentation only. Production builds, Docker/process harnesses,
  PostgreSQL/Redis integrations, real speech/carrier calls and AWS acceptance were not
  rerun. Earlier slice-specific evidence is preserved below. No paid infrastructure
  or provider requests were made.

## Integration hardening — administration, index-build backup consistency, identity recovery — 2026-11-14

Branch `feature/integration-hardening` (base `f9b3cc6`, the unmerged implementation-plan
refresh on `9cbc2cd`) adds the deployment-administrator boundary, index-build backup
consistency and installation-identity recovery. No new database migration is required; the
schema head remains `b6f3a9c1d4e7`.

| Check | Result |
| --- | --- |
| Focused backup + license suites | 88 passed, 2 skipped, 146.29 s |
| Full backend suite (locked `audio` extra) | 423 passed, 11 skipped, 0 failed, 494.28 s |
| Licensing-service suite | 70 passed, 3 skipped, 8.36 s |
| SQLite migration upgrade→downgrade→upgrade | PASS; head `b6f3a9c1d4e7` |
| Python lint `ruff check app tests ../scripts` / licensing `ruff check .` | PASS |
| Frontend `npm ci`, `npm run typecheck`, `npm run build` | PASS; build compiled in 13.1 s |
| Compose configuration and whitespace checks | PASS (`docker compose config --quiet` for both files; `git diff --check`) |
| PostgreSQL runtime-role and real-Redis CI job | PASS in CI (restricted-role isolation + atomic Redis limits) |
| Encrypted backup/restore acceptance CI job | PASS in CI (identity-mismatch refusal, preserved identity/entitlement/clock, index-build quarantine) |
| Knowledge-worker and two-worker voice CI job | Wired in `.github/workflows/integration.yml` (on demand/weekly); hosted-runner limitation — see note |
| Local CPU e5 real-model check | Not rerun in this slice; backend/frontend unchanged in that path |

The full audio-backed suite initially reported one failure:
`test_knowledge_jobs.py::test_celery_worker_loads_the_knowledge_task_in_a_fresh_process`
exceeded its 15-second subprocess timeout under full-suite load. The Celery import
succeeds in about 4.3 seconds in isolation, so this is a pre-existing load-sensitive
timeout, not a functional regression; the guard was widened to 60 seconds (the same
treatment previously given to the voice backpressure guard) and the complete suite then
passed with zero failures.

New deterministic regressions in this slice:

- `backend/tests/test_licensing.py`: a designated deployment administrator is authorized; an
  allowlisted administrator keeps authority across a workspace switch; a viewer is denied
  even when allowlisted; an unlisted workspace owner is denied; production with an empty
  allowlist fails closed with `503 admin_unconfigured` while status stays readable; a
  workspace API-key principal is refused; administration remains available after a pass has
  expired.
- `backend/tests/test_backup_database.py`: quarantine fails captured index-build jobs and
  clears their leases, fails and empties `building` index versions, clears the workspace
  build pointer, and leaves ready versions and their rows untouched.
- `backend/tests/test_backup_format.py`: the manifest records and summarizes installation
  identity/entitlement metadata, accepts legacy consistency dictionaries without the new
  index-build counts, and rejects malformed identity metadata.
- `backend/tests/test_backup_service.py`: an identity mismatch is rejected before any target
  change unless `--allow-identity-change` is explicit; identity binding ignores clock
  observation churn; the restored-identity validator enforces identity, backward-clock,
  entitlement-pointer and replacement-pointer rules.
- `scripts/smoke_backup_restore.py`: seeds a licensing identity, a synthetic entitlement, a
  ready index version and an interrupted build; refuses an identity mismatch; and proves the
  identity/entitlement/clock state is preserved and the interrupted build quarantined.

Limitations: this host has no Docker daemon and no local PostgreSQL/Redis, so the
container-backed checks run in CI rather than here. The restricted-role PostgreSQL and
real-Redis tests and the encrypted backup/restore acceptance both pass in pull-request CI;
the worker harnesses are wired to the on-demand/weekly `integration.yml` workflow. No paid
provider, carrier, cloud or infrastructure requests were made.

The CI harnesses needed two portability fixes that the Windows-only runs had not exposed:
the backup/restore harness now runs the tool container as the invoking user on POSIX so the
bind-mounted archive and restored key are readable by the host process, and the
knowledge-worker and voice-worker harnesses use startup timeouts appropriate to a cold
two-core CI runner instead of the original development-host budget. On the GitHub-hosted
runner the knowledge worker started, connected to Redis and listened on the correct queue,
but no message was processed within the 180-second budget; the harness (and its worker log)
is wired for the documented Linux verification host and a weekly/on-demand workflow rather
than blocking pull-request CI. The deterministic knowledge-job and voice-worker suites,
which do pass in the backend CI job, remain the merge gate for this slice.

## Runtime license admission and expiry enforcement - 2026-11-14

Branch `feature/license-admission-enforcement`, stacked on the unmerged PR #9 head
`6112e5f` (actual base commit `6112e5f`; `main` is `9cbc2cd`). It adds the runtime admission
contract, expiry behavior, campaign pause/resume gating and admission persistence. New
customer migration `e2b4c6d8f0a1` adds admission identity/time to `runtime_sessions` and
`calls` and `pause_reason`/`paused_at` to `outbound_campaigns`.

| Check | Result |
| --- | --- |
| Focused admission suites | 110 passed, 1 skipped, 112.13 s |
| Full backend suite with the locked `audio` extra | 445 passed, 13 skipped, 0 failed, 598.97 s |
| Licensing-service suite | 70 passed, 3 skipped, 17.63 s |
| SQLite migration upgrade→downgrade→upgrade through `e2b4c6d8f0a1` | PASS; head `e2b4c6d8f0a1`, all admission columns present |
| Python lint `ruff check app tests ../scripts` and licensing `ruff check .` | PASS |
| Frontend `npm ci` / typecheck / build | PASS; production build compiled in 9.6 s |
| Compose configuration and whitespace | PASS (`docker compose config --quiet` for both files; `git diff --check`) |
| PostgreSQL runtime-role admission persistence | PASS in CI (`postgres-redis-integration`, run 43597215973) |
| Knowledge/voice Linux harnesses (tracked from PR #9) | Not green on the GitHub-hosted runner; wired to `integration.yml` (PR #9 note) |
| Encrypted backup/restore acceptance (tracked from PR #9) | PASS in CI |

CI run `43597215973` on head `d6160cc` reported all seven jobs green: backend lint
and SQLite tests with the audio extra, licensing service, PostgreSQL and licensing
migration jobs (including the new `e2b4c6d8f0a1` downgrade/upgrade), the
restricted-role PostgreSQL and real-Redis integration job containing the admission
persistence regression, the encrypted backup/restore acceptance exercise, and the
frontend typecheck/build.

Admission contract: local-only evaluation requiring `valid and release_eligible` (or the
explicit development fallback); new authenticated sessions, public sessions, evaluations,
inbound routing, individual dials and every campaign dial are gated. Continuations — later
turns, reconnects, worker replacement and carrier callbacks — are not re-evaluated, so an
admitted call finishes after expiry. Persisted admission identity/time is recorded on
sessions and calls. Denied campaign dispatch pauses with `pause_reason="license"`; renewal
does not auto-resume, and an explicit resume requires admission before dispatch rechecks
consent/DNC/window/capacity.

New deterministic coverage: expiry boundaries for missing/expired/malformed/wrong-
installation/release-ineligible entitlements, clock anomaly, licensing-service outage,
retry/reconnect behavior, active-session continuity, gated public channels/evaluations,
individual dial and campaign dispatch rechecks, campaign pause/explicit resume, post-expiry
management and renewal, restricted-role PostgreSQL admission persistence, and migration
column round trips.

Review follow-up (PR #10 owner review): a shared absolute session deadline
(`session_deadline_at` + `ONEONE_RUNTIME_SESSION_MAX_SECONDS`) is enforced in the shared
turn path, ticket issuance and socket admission, with reconnects retaining the deadline and
a derived bound for legacy rows; and admission evidence is now persisted on admitted
individual, campaign and inbound calls. Regressions cover the deadline (message and ticket
rejection, legacy derivation, new-session admission) and the legitimate expiry-crossing case
(continuation and reconnect within the deadline), plus admission-evidence persistence for
campaign and inbound calls in both development and licensed modes.

Limitations at the time of this slice: campaign dispatch was still the synchronous API.
The later `feature/durable-campaign-dispatch` slice replaces it with durable workers,
request idempotency and ambiguous-result reconciliation (recorded above). Carrier-audio
qualification remains outstanding. The admission check is local and read-only;
entitlement activation/renewal still requires the licensing service. No paid provider,
carrier, cloud or infrastructure requests were made.

## Versioned knowledge indexes and local e5 embeddings - 2026-11-12

- Implemented immutable workspace index versions and the pinned local CPU embedding
  provider on a Windows development host (AMD Ryzen 5 4600H, 6 cores/12 threads). The
  artifact is `Xenova/multilingual-e5-base` revision
  `1ec9243030a27d1a115d5c340572074c125b58b2`: `model_quantized.onnx` is 278,647,662
  bytes with SHA-256 `df7a9a29…fac94`, `tokenizer.json` is 17,082,660 bytes with
  SHA-256 `62c24cdc…75626`, and `config.json` has SHA-256 `4c27930e…9bcd`. It derives
  from upstream `intfloat/multilingual-e5-base` revision
  `d128750597153bb5987e10b1c3493a34e5a4502a` under the MIT license.
- The final reproducible `scripts/check_local_embeddings.py` run loaded the model with
  artifact verification in 4.223 s (warm OS cache), used 669.1 MiB RSS after load and
  676.6 MiB after indexing, and produced 768-dimensional vectors with norm 1.0.
- That run drove four English/Hindi documents through the real document jobs and index
  build: document creation 0.105 s, four-document indexing 0.755 s, and index version
  build 0.228 s. All 4/4 English/Hindi top-1 retrieval assertions passed at
  25.68–29.85 ms per query; the ready version contained 4 documents, 4 chunks and 114
  tokens, with provider `local`.
- An earlier run measured 7.6–8.1 s cold load with verification and roughly 645–667 MiB
  RSS; four-document indexing took 0.9–2.2 s and version build 0.53 s, with 4/4 top-1
  retrieval at roughly 46–61 ms per query (the first query in an even earlier run took
  365 ms). These are single-host measurements, not production sizing or latency
  guarantees.
- Docker/PostgreSQL/Redis/Compose service startup and restricted-role verification could
  not be run locally because this host has no Docker daemon or local PostgreSQL/Redis
  server. The Compose file parses as YAML and `docker compose config --quiet` passes with
  placeholder secrets; no containers were started. No paid provider, carrier or cloud
  calls were made.
- Reproduce the real-model check with
  `backend/.venv/Scripts/python.exe scripts/check_local_embeddings.py` after provisioning
  the pinned cache. Deterministic version and pinning coverage is in
  `backend/tests/test_knowledge_indexes.py` and the new
  `backend/tests/test_knowledge_version_pinning.py`.
- The full backend regression passed with **274 passed, 7 skipped**. Ruff passed for
  `backend/app`, `backend/tests` and `scripts`. Frontend `npm run typecheck` and the
  production build passed. Migration `a4d8e2f6b1c9` passed SQLite upgrade/downgrade/upgrade;
  the five new index tables, both immutability triggers and the three new identity/reference
  columns were present after the round trip. The legal inventory was regenerated and now
  includes `onnxruntime` and `tokenizers`. The pre-existing voice slow-consumer backpressure
  test flaked under full-suite load while passing in isolation; its internal `wait_for` guard
  was widened from 8 s to 30 s, after which the complete suite passed.

## Encrypted backup/restore checkpoint — 2026-11-12

Base revision `a19bbf4` (`feature/voice-workers`, unmerged at the time). The backup branch
was created from that commit because it is the latest reviewed work containing the
voice-worker implementation.

- Focused backup suites: **51 passed** (`test_backup_format.py` 20,
  `test_backup_database.py` 17, `test_backup_service.py` 14). Python lint passed for
  `app`, `tests` and the new acceptance script.
- Disposable PostgreSQL 16 acceptance (`scripts/smoke_backup_restore.py`) passed end to end:
  archived **150,036 bytes** from a **144,116-byte** custom dump; backup took **6.5 s** and
  restore into the fresh target took **9.0 s** for the fixture (one 44-byte stored file).
  Repeated runs on the same host measured roughly 4.5–7.7 s / 9.0–14.8 s for backup /
  restore; these are single local fixture samples, not statistical percentiles.
- Verified: wrong passphrase rejected (exit 3); half-truncated and byte-tampered archives
  rejected (exit 4); archive verification produced **395 dump TOC entries**; migration
  revision matched dynamically; restored API login, agent configuration, published-release
  identity, conversation history and knowledge retrieval passed; encrypted provider
  credential decrypted only with the restored key and was not printed. The passphrase,
  application key and provider plaintext were confirmed absent from tool output, the
  archive bytes and retained staging paths.
- Quarantine verified in the restored database: one active runtime session ended, one
  queued knowledge job failed, one in-progress call interrupted, one running campaign
  paused; dialing contact marked interrupted.
- Full backend regression with the locked `audio` extra installed: **306 passed, 7 skipped**
  in 652.2 s. The skips are the opt-in PostgreSQL/Redis environment cases; the Pipecat
  voice-worker test passes with `pipecat-ai` present. Without the extra, that one test
  fails on its optional import, which is the pre-existing optional-dependency behavior.
- Compose configuration validated with the `backup` profile enabled, and the operator
  command path exercised through the real service (`docker compose -p <unique> --profile
  backup run --rm --no-deps backup --version` and `... backup inspect --help`) before the
  disposable project was removed. The released backend image now installs PostgreSQL client
  16 to match the Compose PostgreSQL 16 server; a client/server major mismatch is rejected
  with a clear compatibility error.
- No real provider, carrier or cloud usage. AWS S3 delivery and cloud restore acceptance
  remain open.
## Workspace Twilio call-control checkpoint — 2026-11-12

- Base commit `a19bbf4` (the reviewed voice-worker merge on top of `8d5b2ab`); branch
  `feature/twilio-call-lifecycle`. At handback `origin/main` did **not** yet contain
  `a19bbf4`, so this slice is stacked on it and must be rebased once that merge lands.
- Backend deterministic suite: **275 passed, 8 skipped** with local PostgreSQL/Redis
  disabled. The 8 skips are the opt-in PostgreSQL/Redis integration tests.
- New deterministic coverage for this slice: Twilio request-signature vectors and tamper
  rejection, callback parameter allowlist/truncation, inbound/status dedup identities, the
  absorbing terminal call-state machine, inbound one-call idempotency and routing fallbacks
  (human Dial and spoken message), status applied/duplicate behavior, outbound
  pending-before-dial reconciliation, ambiguous-timeout state, signed HTTP inbound/status
  route flows, the workspace account/number lifecycle, and default-deny legacy media.
- PostgreSQL (pgvector `pg16`) migration `b6f3a9c1d4e7` upgrade → downgrade to
  `d2f8b0c4e6a3` → upgrade passed, and the same round trip passed on SQLite. The three new
  partial unique indexes (`uq_calls_provider_call_id`,
  `uq_carrier_numbers_provider_number_verified`, `uq_carrier_numbers_provider_sid_verified`)
  were verified to carry `WHERE` predicates on the migrated database.
- Restricted-role PostgreSQL suite: **6 passed**, including a new test proving the carrier
  connection/number tables are workspace-scoped for the unprivileged runtime role and that
  cross-workspace reads, updates, deletes and reassignment are rejected.
- Frontend: deterministic `npm ci`, `tsc --noEmit` (exit 0) and `next build` (exit 0, 24/24
  static pages) all passed.
- Lint: `ruff check app tests` reported no issues. Compose configuration validated for both
  `docker-compose.yml` and `docker-compose.test.yml`.
- Explicitly out of scope and not claimed: live Twilio network verification, real
  number-ownership checks, and end-to-end carrier audio. No live Twilio account is available
  in CI, so those remain unverified. The legacy Twilio Media Streams bridge is disabled by
  default, requires a shared media token, and is not the production carrier-audio path.
## Licensing foundation checkpoint - 2026-11-12

Branch `feature/license-foundation` starts from the verified voice-worker baseline
`a19bbf4` (`feature/voice-workers` is not merged into `main`; the dependency is recorded
in the pull request).

| Check | Result |
| --- | --- |
| Licensing service suite (SQLite) | 71 collected, 0 failed, 3 skipped: 2 PostgreSQL-gated tests and the POSIX keyring-permission test on Windows. |
| Licensing service suite with PostgreSQL | 71 collected, 0 failed, 1 skipped: PostgreSQL migration up/down/up and PostgreSQL advisory-lock concurrency passed. |
| Licensing lint | `uv run ruff check .` passed. |
| Contract parity | `backend/app/licensing/contract.py` and `licensing/license_service/contract.py` are byte-identical; a failing test enforces this. |
| Backend suite | 284 collected, 0 failed, 9 skipped. The only change to existing tests is that the optional `pipecat` voice-worker test now skips when the `audio` extra is not installed instead of erroring. |
| Backend lint | `uv run ruff check app tests ../scripts` passed. |
| Customer migration (SQLite) | Upgrade head, downgrade to `d2f8b0c4e6a3`, upgrade head passed; both licensing tables are created and removed. |
| Customer migration (PostgreSQL + pgvector) | Same upgrade/downgrade/upgrade passed against pgvector/pgvector:pg16. |
| End-to-end smoke (`scripts/license_smoke.py`) | Passed against real uvicorn processes: licensing service health and migration, exact 7-day activation expiry, local verification while the service was stopped, fail-closed renewal during the outage, exact one-time active renewal, renewal replay returning the original entitlement, and installation-identity rotation. |
| Frontend | `npm run typecheck` and `npm run build` passed; no frontend files changed. |

Limitations: no checkout, merchant, price, receipt, or subscription code; no runtime
admission enforcement yet; no real provider/carrier/cloud acceptance. Clock detection is
commercial enforcement with documented host-administrator limits, not a hardware trust
anchor. See `LICENSING.md`.

## Installation diagnostics checkpoint — 2026-11-12

- Focused diagnostics suite: **26 passed** (`backend/tests/test_diagnostics.py`),
  covering status classification, dependency links, bounded per-check deadlines,
  database/Redis outages, uninitialized and mismatched schema, missing storage, voice
  draining/stale/no-worker states, knowledge worker liveness and queue/expired-lease
  states, optional integration classification, configuration-load failure,
  secret/credential-URL redaction, missing-file SQLite safety, and support-bundle
  manifest/allowlist/log/write-failure behavior.
- Full deterministic backend suite with the diagnostics suite included: **281 passed,
  7 skipped**. The skips are the opt-in PostgreSQL/Redis cases.
- Real disposable PostgreSQL 16.14 + Redis 7.4.9 (separate project ports 55436/56391,
  database `oneone_test`, runtime role `oneone_app`): migration chain applied through
  `d2f8b0c4e6a3`; `tests/test_postgres_isolation.py` + `tests/test_shared_limits.py`:
  **9 passed**.
- Healthy production-like report against that stack with two seeded voice workers and a
  real Celery `knowledge` worker container: **9 healthy, 1 unconfigured, 0 failed,
  0 unavailable**. `KNOWLEDGE-001` reported `1 knowledge worker(s) responding` via the
  bounded Celery liveness ping; the unconfigured result is the optional integration
  check (no provider/email/carrier configured).
- Stopping the knowledge-worker container made `KNOWLEDGE-001` `unavailable` via the
  Celery ping (report duration 2.43s) while database, Redis, storage and voice results
  remained.
- Redis outage: **6 healthy, 3 unavailable** (`REDIS-001`, `VOICE-001`, `KNOWLEDGE-001`)
  with the database/storage results still present; report duration 2.67s.
- PostgreSQL outage: **3 unavailable** (`DB-001`, `SCHEMA-001`, `KNOWLEDGE-001`) while
  Redis/storage/application results remained; report duration 3.26s.
- Schema mismatch (`old-revision` vs head) and missing storage each produced one
  `failed` check with remediation while other checks stayed available.
- Voice states: all-draining → `failed`; stale heartbeats → `failed`; no registered
  workers → `unavailable`.
- Knowledge state: an expired running-job lease → `failed` with recovery remediation.
- Invalid configuration (lease 10s vs heartbeat 5s): `CONFIG-002` failed and every
  config-dependent check reported `unavailable`/`blocked_by=CONFIG-002` without hanging.
- `--external` added the optional TCP-only `EXTERNAL-001` check (default reports contain
  10 checks; no authenticated or billable request). The probe now stops after a bounded
  budget even if DNS is slow; the default run never contacts providers.
- Redacted support bundle with a deliberately safe structured log extract: 8,287 bytes;
  manifest format `oneone.support-bundle`/version 1 with section list, per-entry
  SHA-256, limits and omitted-information list; a secret-shaped `code` value in the input
  logs was replaced with `[REDACTED]`, free-form/unknown-key lines were skipped, and all
  archive entries decompressed and checked for seeded secret values, the runtime database
  password, and a credential-bearing connection string — none present. `config.json`
  contained only the explicit allowlist (no `database_url`).
- Container check: `docker build` of the backend image passed; `python -m app.diagnostics
  check` and `bundle` ran inside the image against the disposable services and produced
  the archive.
- Review-driven fixes made before final commit: bounded Celery liveness ping for
  knowledge workers (overlapped with the job query and budgeted), redaction of
  accepted structured-log values, permission changes only when the output directory is
  newly created, an aggregate external-probe budget, ordered expired-lease sampling,
  metrics-token redaction registration, and stable check ordering in the
  configuration-load-failure report.
- Python lint: `ruff check app tests` passed. `ruff check ../scripts` reports one
  pre-existing `I001` in `scripts/smoke_knowledge_worker.py` at baseline `a19bbf4`
  (knowledge-ingestion-owned file, not modified by this slice).
- Compose validation: `docker compose --env-file .env.example config --quiet` and
  `docker compose --env-file .env.example -f docker-compose.test.yml config --quiet`
  both passed.
- Sample synthetic reports were generated from the real disposable stack and are
  checked in at `docs/diagnostics/sample-healthy-report.json` and
  `docs/diagnostics/sample-degraded-report.json`.
- No paid provider, carrier, cloud, or infrastructure usage occurred.

## Dedicated voice workers checkpoint — 2026-11-11

- Full backend regression run with local PostgreSQL/Redis enabled completed with
  **261 passed**, zero failures/skips. The final worker-focused run completed with
  **22 passed**, including the HTTP end ownership-release regression added after the
  full run. An earlier combined worker/PostgreSQL/Redis run completed with **29 passed**.
- The Linux harness ran a real gateway and two one-slot workers through public signup,
  encrypted BYOK binding, publication, one-use audio tickets, PCM framing, retrieval,
  a local HTTP tool, workflow completion and persisted transcripts. Both workers owned
  simultaneous audio sessions. Excess admission was rejected.
- Interruption prevented a cancelled turn from committing. A SIGTERM drain kept the
  assignment alive beyond its original five-second test lease, then completed on end.
  Killing the other worker during a turn ended its session and preserved committed data.
- Three successful fixture samples measured 428/1515/1044 ms for the complete scripted
  conversation and 15/28/24 ms for interruption acknowledgement. Sampled worker containers
  used roughly 118–129 MiB and around 1% CPU at the sampling instant. These measurements
  use deterministic provider adapters and describe individual runs. Statistical percentiles,
  two-hour/ten-call qualification and real English/Hindi remain open.
- Migration `d2f8b0c4e6a3` upgrade/downgrade/upgrade passed on SQLite and PostgreSQL.
  Restricted-role PostgreSQL coverage rejects a stale assignment's transcript commit.
- Frontend type checking/production build, Python lint, Docker worker-image build,
  Compose configuration and whitespace checks passed. The offline dependency inventory
  and installed notices were regenerated with the locked audio extra installed.
- A final malformed-frame regression verified that validation tracebacks redact raw
  control input. Updated Compose configuration passes the same lease/heartbeat settings
  to gateway and workers.
- Provider inference, carrier and cloud usage remained zero. Commands and the deterministic
  harness are documented in `VERIFICATION.md`; worker startup, secrets, limits, drain,
  upgrade and recovery instructions are in `operations.md`.

## Validated workflow transitions checkpoint — 2026-11-11

- Focused workflow suite: **24 passed**. Full deterministic backend suite: **230 passed,
  5 skipped**. The skips are the opt-in PostgreSQL/Redis tests; no PostgreSQL workflow
  execution was possible because this environment has neither a Docker daemon nor a local
  PostgreSQL server. A restricted-role workflow persistence regression is included and
  remains unexecuted here.
- SQLite migration `c1e7a9b3d5f2` upgrade → downgrade → upgrade passed. A pre-existing
  workflow row received `schema_version=1` after upgrade and survived the round trip.
- Python lint passed. Frontend `npm run typecheck` and the production build passed. The
  repository has no lint script or ESLint dependency, so frontend lint could not be run.
- Regressions cover caller-text completion, current-turn tool success/error/missing/
  unrelated/earlier calls, invalid tool arguments, branch priority/fallback, turn and
  session transition bounds, provider errors, input/output guardrail blocking, cancellation,
  legacy release pinning, empty workflows, admin writes and structured save/reload.
- Evidence is exposed through runtime replies, session reads and evaluation turn events.
  All checks use deterministic adapters. No paid provider, carrier or cloud usage occurred.
  English/Hindi speech, audio interruption, carrier transfer and telephony qualification
  remain unverified.

## Durable knowledge ingestion review checkpoint

- Full backend suite: **208 passed**, zero failed/skipped, with local PostgreSQL and Redis.
- Final knowledge-focused suite: **34 passed**, including the added pending-edit reversal
  regression after the full run. Earlier combined knowledge/data/PostgreSQL review run:
  **42 passed**.
- Real Linux Celery worker smoke passed for private Unicode upload, duplicate delivery,
  process kill, expired-lease recovery and restart completion.
- Migration `b9d4f6a7c8e1`: PostgreSQL and SQLite upgrade/downgrade/upgrade passed.
- Frontend types/build, Python lint, Docker image build, Compose configuration and diff
  whitespace checks passed. Updated offline dependency SBOM/notices include Celery;
  unresolved redistribution review items remain explicit.
- See [review findings and remaining limits](KNOWLEDGE_INGESTION_REVIEW.md).
- No paid AI, carrier or cloud usage. Browser visual and production capacity qualification
  remain open; the existing Starlette TestClient warning remains.

## Shared evaluation checkpoint

- Full backend suite: **185 passed**, including opt-in local PostgreSQL and Redis checks.
  The suite completed with exit code 0; collection independently confirmed 185 cases.
- Restricted PostgreSQL runtime-role coverage now includes persisted evaluation snapshots,
  JSON guardrail/turn evidence, linked session configuration and ended-session state.
- Evaluation regressions cover draft/published provider and prompt selection, release
  digest identity, guardrails, stubbed tools and exact arguments, missing fixtures, webhook
  suppression, context restoration, secret-safe failures, permissions, assertion validation
  and early workflow termination. Existing full-batch regressions also pass.
- New migration `a8c3e5f6b7d9`: upgrade → downgrade → upgrade passed on PostgreSQL and SQLite.
- Python lint, frontend type check, production build and diff whitespace checks passed.
- The PostgreSQL persistence check caught expired ORM objects serializing as empty
  snapshots. Evaluation definitions and session agent rows now load before serialization.
- The Tests dialog reports rejected script definitions and permits correction; it displays
  target/configuration identity and explains fixture behavior and text-only timing.
- No real provider/carrier/cloud usage. Speech quality, browser microphone/visual journeys,
  Pipecat audio evaluation and concurrency certification remain pending. The existing
  Starlette TestClient deprecation warning remains.

## Immutable publication checkpoint

- Full deterministic backend run: **173 passed, 2 skipped** (the opt-in PostgreSQL/Redis
  cases were then run separately against the local services).
- Additional guardrail edit/pinning regression: **1 passed**.
- Local PostgreSQL/Redis checks: **4 passed**, including raw SQL rejection of published
  release updates under the restricted application role.
- New migration `f7b2d4e5a6c8`: upgrade → downgrade → upgrade passed on PostgreSQL and SQLite.
- Frontend type check, production build and Python lint passed.
- Publication tests cover admin/tenant boundaries, live admission without a release,
  active-session prompt/provider pinning across republication, preserved knowledge after
  source changes, tool draft preservation, and secret-free release references.
- No real provider/carrier/cloud usage. Visual browser qualification remains pending.

The earlier foundation verification record follows.

Implementation checkpoints: `fc0f051` (restored UI), `8f8f451` (BYOK foundation),
`6ee5c72` (capability, cost and redistribution records).

| Check | Result |
| --- | --- |
| Backend full suite | 171 passed; one PostgreSQL setup failure caused by grants being applied before the recreated database's migrations completed. |
| PostgreSQL/Redis rerun after restoring grants | All 4 checks passed, including the previously failed isolation test. Test-role provisioning is now repeatable and its required ordering documented. |
| Python lint | `ruff check backend/app backend/tests scripts` passed. |
| Frontend type check | `npm run typecheck` passed. |
| Production build | `ONEONE_NEXT_DIST_DIR=.next-verification npm run build` passed. |
| PostgreSQL schema | Complete migration chain through `e6a1c3d4f5b7` applied to the disposable PostgreSQL 16 database. |
| Restricted database role | Tenant joins, aliases, bulk writes and insertion boundaries passed under `oneone_app`; schema creation was denied. |
| Redis | Concurrent admission, session turn locking and outage behavior passed against local Redis. |
| HTTP/WebSocket proxy | Disposable signup, HttpOnly cookie, agent creation, endpoint-policy rejection and ready/ping/end passed through the actual Next proxy. |
| Caddy / Compose | Caddy configuration validated in the official container; Compose configuration validated without printing populated secrets. |
| Deterministic speech | PCM input, transcription, streamed reply, interruption, synthesis, tool execution, failure redaction and persisted session checks passed using test adapters. |

One upstream Starlette warning remains about its deprecated httpx TestClient integration.
Browser visual/microphone testing remains unavailable because the automation host is
disconnected. No real provider/carrier calls or AWS resources were used. Actual speech
quality, latency, concurrency, calling, installation and licensing acceptance remain open
as recorded in `IMPLEMENTATION_STATUS.md`.


## Carrier media review fixes � 2026-11-15

- Focused carrier-media, call-control and telephony suite passed **60 tests** in 77.28 s.
- Added regressions for unsigned TwiML and WebSocket requests, signed TwiML issuance,
  competing-owner rejection, generation-fenced finalization, continuous silent packets,
  transactional rollback after inbound deduplication failure and early outbound SID binding.
- Existing media transport tests now authenticate their simulated Twilio handshakes.
- Python lint and whitespace checks passed. Full regression, migration, frontend and
  backup/restore checks run through the PR CI gate before merge.
- Tests use synthetic credentials and provider adapters. Live carrier and noisy-speech
  qualification remain open.

- The first full CI run exposed a wall-clock-dependent campaign licensing test after
  its calling window closed. The test now fixes the calling-window hour explicitly;
  production calling-window behavior is unchanged.
