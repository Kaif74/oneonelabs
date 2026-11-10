# Verification record — 2026-11-10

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
