# Implementation status — 2026-11-11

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

This work covers deterministic text/runtime behaviour. It does not qualify English/Hindi
speech, audio interruption, carrier transfer or telephony latency. A PostgreSQL
restricted-role regression for workflow persistence exists but was not executed in this
environment because neither a Docker daemon nor a local PostgreSQL server was available;
SQLite migration up/down/up and the deterministic backend suite passed. The frontend
typecheck and production build passed; the repository has no lint script or ESLint
dependency, so `npm run lint` could not be run.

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
[installation diagnostics](DIAGNOSTICS.md). This completes the diagnostic slice of
Milestone 4; signed versioned images, the installer/CloudFormation path, the protected
setup wizard, licensing, and off-host encrypted backup/restore remain outstanding.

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
| 2 — Execution | Real speech/provider failure, cancellation and capacity qualification. Separate voice workers, validated workflows, durable ingestion, shared text evaluations, immutable publication/session pinning, pinned local CPU e5 and workspace-owned versioned 768-dimensional indexes are implemented. Real English/Hindi e5 text ingestion/retrieval passed; two-worker voice admission, tool/retrieval conversation, interruption, draining and process-kill checks pass with deterministic providers. Docker/PostgreSQL release checks and ten-call/voice quality qualification remain open. |
| 3 — Calling | Workspace-owned Twilio accounts with REST-verified number ownership, signature-verified inbound/status callbacks, deduplicated deliveries, an absorbing call state machine and ambiguous-outbound reconciliation are implemented. Outstanding: live Twilio network verification and number-ownership checks (no live account in CI); session-specific carrier-media authorization and carrier-audio qualification; DTMF/silence/transfer/failure cleanup; 15-minute and workspace/platform admission limits across all calling; Exotel domestic India adapter; durable campaign jobs/outbox/attempts; consent evidence, DNC/destination/window checks; private recordings with consent, retention/deletion/export. |
| 4 — Installation | Versioned signed images; idempotent image-based installer; CloudFormation; protected single-use first-owner/setup administrator; domain/license/provider/routing/diagnostic wizard; private S3/instance-role access; encrypted off-host backup/restore; worker draining, schema-aware upgrade/recovery and redacted diagnostics; independent handoff. Redacted local diagnostics and support bundles are implemented (see [installation diagnostics](DIAGNOSTICS.md)); versioned signed images, the installer/CloudFormation path, the setup wizard, licensing, and encrypted off-host backup/restore remain. |
| 5 — Access passes | Implemented: a separately deployed licensing service with an independent database and private Ed25519 signing key; administrative CLI/API pilot issuance with hashed activation tokens; installation-bound, locally verified 7/30-day entitlements; transactional activation/renewal with replay, installation-mismatch, revocation and concurrency handling; key rotation through key ids and a public verification-key set; monotonic clock observation and backward-clock detection; installation identity rotation and documented recovery; explicit labeled development mode; migration up/down/up on SQLite and PostgreSQL; and a real-process end-to-end smoke test. Pending: checkout/payment, receipts, and runtime admission enforcement — expiry must stop new preview/inbound sessions and outbound dispatch, let active calls finish, keep login/data/export available, and require an explicit campaign resume after renewal. |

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
