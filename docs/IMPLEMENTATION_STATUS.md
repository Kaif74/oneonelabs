# Implementation status — 2026-11-10

This is a development baseline and the first BYOK browser-runtime foundation. No release
or cloud/provider/carrier certification is claimed. The product boundaries are Linux
x86-64 CPU hosting, customer-owned provider/carrier accounts, 7-day/30-day activation
passes, English/Hindi and India/US qualification, and an eventual target of 10 simultaneous
calls. Those are targets until the corresponding acceptance exercises pass.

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
- [ ] Browser visual/microphone journey: the browser automation host is disconnected.
- [ ] Real bounded English/Hindi conversation, code-switching/noise and interruption timing.
- [ ] Full audit of all legacy carrier/media/storage paths. Carrier media and callbacks remain
      pilot-only; they are not covered by browser-ticket certification.

The voice adapter currently runs inside the API process, not the planned separate Pipecat
pool. Immutable publication and session configuration pinning are now implemented. The
Versions screen separates restorable draft snapshots from published releases. Live sessions
require publication; previews freeze their starting draft. Credentials remain revocable
references rather than secret copies. This does not complete licensing or calling acceptance.

Scripted text evaluations now use the same pinned session execution path, with draft or
published targets, persisted release/configuration identity, per-turn evidence and assertions.
Business tools use explicit fixtures and lifecycle webhooks are suppressed during evaluation.
Text timing excludes speech. Pipecat audio/RTVI integration, judges and simulated callers
remain future work; see [evaluation details](EVALUATION_DESIGN.md).

## Remaining release gates

| Milestone | Required work still outstanding |
| --- | --- |
| 2 — Execution | Separate voice workers; validated workflow transitions; CPU multilingual-e5-base/shared versioned 768-dimensional indexes; full provider failure and cancellation qualification. Durable ingestion jobs, shared scripted text evaluations, immutable releases and session pinning are implemented; knowledge is currently copied into the snapshot rather than stored as a shared versioned index. Worker restart/duplicate-delivery smoke checks pass locally; audio and production capacity remain unqualified. |
| 3 — Calling | Twilio account/number verification and complete inbound entry; session-specific carrier media authorization; deduplicated/monotonic callbacks; DTMF/silence/transfer/failure cleanup; 15-minute and workspace/platform admission limits across all calling; Exotel domestic India adapter; durable campaign jobs/outbox/attempts and ambiguity reconciliation; consent evidence, DNC/destination/window checks; private recordings with consent, retention/deletion/export. |
| 4 — Installation | Versioned signed images; idempotent image-based installer; CloudFormation; protected single-use first-owner/setup administrator; domain/license/provider/routing/diagnostic wizard; private S3/instance-role access; encrypted off-host backup/restore; worker draining, schema-aware upgrade/recovery and redacted diagnostics; independent handoff. |
| 5 — Access passes | Separate purchase/activation service with private signing key; locally verified installation-bound 7/30-day entitlements; activation/replay/renewal/clock/restore tests; expiry stops admission and outbound dispatch while active calls finish and data/login/export remain; explicit campaign resume after renewal; receipts/support definition. |

Live checkout requires merchant eligibility, selected gateway and owner-approved prices.
Administrative pilot issuance precedes it. A credible paid-pilot commitment with written
acceptance criteria is required before storefront/broad-release work. No per-minute platform
billing, GPU deployment, source distribution, white-labeling, additional clouds or channels
is part of this first product.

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
