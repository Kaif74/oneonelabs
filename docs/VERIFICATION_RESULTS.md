# Verification record — 2026-11-11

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
