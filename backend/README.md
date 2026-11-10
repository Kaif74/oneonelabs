# OneOne backend

FastAPI/SQLModel application, PostgreSQL/pgvector in Compose and SQLite for development.
See the root [README](../README.md) and [operating notes](../docs/operations.md).

```powershell
uv sync
uv run uvicorn app.main:app --reload --port 8000
uv run pytest -p no:cacheprovider
uv run ruff check app tests ../scripts
```

Set `ONEONE_SECRET_KEY` before storing credentials. Migrations run with `alembic upgrade
head`. Production uses a separate migration service and restricted application role.
Startup performs an idempotent legacy tool-secret migration; back up the database and
encryption key and stop writes before upgrading. A missing encryption key fails startup
when legacy credentials need migration. Public signup remains enabled.

## Provider API

All paths below have the `/api/v1` prefix and require workspace authentication.

| Method | Path | Behavior |
| --- | --- | --- |
| GET / POST | `/provider-connections` | List safe metadata / create encrypted connection (admin) |
| GET | `/provider-connections/events` | Latest 100 workspace audit events (admin) |
| POST | `/provider-connections/{id}/test` | Bounded authenticated account probe (admin) |
| POST | `/provider-connections/{id}/rotate` | Replace encrypted API key; reset test status (admin) |
| POST | `/provider-connections/{id}/revoke` | Remove stored credentials; disable use (admin) |
| GET / PUT | `/provider-connections/agents/{agent_id}` | Read / assign workspace connection IDs (write: admin) |

Connections have `kind` (`llm` / `speech`), name, HTTPS endpoint, model, optional Flux
voice and a write-only `api_key`. Responses expose only `has_credentials`. Do not log
payloads. Account tests do not certify the configured streaming model.

LLM hosts must appear in `ONEONE_PROVIDER_ALLOWED_HOSTS`; addresses must all be public.
Requests pin the validated IP while preserving Host/SNI and certificate verification.
Speech is restricted to `https://api.deepgram.com`, model `nova-3`, and a supplied
`flux-*-en` or `flux-*-hi` voice. Consult Deepgram's catalog for actual voice IDs.
No provider failure silently selects another connection or installation key.

## Runtime protocol

Create `POST /runtime/sessions` with `agent_id` and `preview: true`. Then obtain
`POST /runtime/sessions/{id}/connection-ticket?transport=stream` (or `audio`). The ticket
is valid for 60 seconds, one use, this authentication session and this transport.
Connect with the same cookie/bearer, an allowed `Origin`, and WebSocket subprotocols
`["oneone.runtime.v1", "ticket.<ticket>"]`. Do not put keys/tickets into URLs.
Viewers cannot create tickets or open mutable runtime sockets. Only one browser socket
per runtime session is admitted; abandoned leases expire in 930 seconds.

| Direction | Event | Contents |
| --- | --- | --- |
| server | `session.ready` / `audio.ready` | Session, protocol; audio format/sample rate for voice |
| client | `user_message` | `text`, 1–4000 characters |
| client | PCM binary | Voice only: little-endian PCM16 mono 16 kHz, real-time rate |
| server | `transcript.user` | Final recognized user text |
| server | `assistant.started` | Reply begins |
| server | `assistant.delta` | Provider text delta; full validated text when output rules buffer |
| server | `assistant.completed` | Reply, citations, tool results, runtime status |
| server | PCM binary | Voice reply in PCM16 mono 16 kHz |
| server | `audio.started` / `audio.completed` | Playback lifecycle |
| server | `audio.interrupted` | Stop and clear local playback immediately |
| client | `interrupt` | Voice playback/generation interruption |
| client | `end` | Finish and persist session |
| client/server | `ping` / `pong` | Keepalive |
| server | `error` | Redacted failure detail; no provider substitution |

Provider turns use the same retrieval/tool/guardrail path as HTTP and evaluations. SSE
tool fragments are assembled before argument validation/execution. Tool rounds, reply
length, arguments, audio input rate, queues and timeouts are bounded. A cancelled
generation cannot finalize a turn; an already-executed external tool is not reversible.
Output guardrails intentionally defer text/speech until full-output validation.

The speech adapter currently runs in the API process. The planned separate Pipecat
voice-worker pool, durable jobs and licensing admission are not implemented. Immutable
releases and per-session configuration snapshots are implemented. Interruption reconciliation of exactly what
was heard still needs real playback measurements; transcript text is not proof of audio
delivery. Preview sockets have a 15-minute bound. Local audio requires explicit opt-in.

Call/recording/carrier endpoints remain partial; refer to the root capability matrix.
OpenAPI is available at `/docs` on the private backend. `/healthz` and `/metrics` are
management endpoints and are not routed through the public Caddy configuration.
