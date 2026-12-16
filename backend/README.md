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
| POST | `/provider-connections/verify-and-connect` | One bounded synthetic text inference, then save Groq credentials on success (interactive admin) |
| GET | `/provider-connections/events` | Latest 100 workspace audit events (admin) |
| POST | `/provider-connections/{id}/test` | Bounded authenticated account probe (admin) |
| POST | `/provider-connections/{id}/rotate` | Replace encrypted API key; reset test status (admin) |
| POST | `/provider-connections/{id}/revoke` | Remove stored credentials; disable use (admin) |
| GET / PUT | `/provider-connections/agents/{agent_id}` | Read / assign workspace connection IDs (write: admin) |

Connections have `kind` (`llm` / `speech`), name, HTTPS endpoint, model, optional Flux
voice and a write-only `api_key`. Responses expose only `has_credentials`. Do not log
payloads. Account tests do not certify the configured streaming model.

The catalog advertises `verify_and_connect` and `default_model` for the Groq
preset. The interactive verify route accepts `{provider, api_key, model?, name?}`.
It sends one small, potentially billable synthetic Chat Completions request to
Groq's fixed endpoint for a model on the preset's supported list. It never sends
conversations, connects a call, or executes tools. OpenAI and all other providers
still use the legacy setup path; there is no new verified default for them.
The response contains the saved `connection` and one-shot `verification`
(`state: verified`, `capability: llm`, `mode: inference`, requested `model`). It is
not a guarantee of streaming, tool support, deployment identity behind a vendor
alias, or speech. The existing account-test status remains separate. Failed probes
do not save the credential. Expected probe errors expose a safe `detail.code` and
`detail.message`; upstream error bodies and keys are never returned. Production
verification uses the shared workspace limiter and a fixed local concurrency cap.
The incoming request is capped at 32 KiB before parsing. The outbound deadline bounds
waiting on DNS, not the lifetime of an OS resolver thread that has already started.

LLM hosts must appear in `ONEONE_PROVIDER_ALLOWED_HOSTS`; addresses must all be public.
Requests pin the validated IP while preserving Host/SNI and certificate verification.
Speech is restricted to `https://api.deepgram.com`, model `nova-3`, and a supplied
`flux-*-en` or `flux-*-hi` voice. Consult Deepgram's catalog for actual voice IDs.
No provider failure silently selects another connection or installation key.

## Campaign CSV preflight

An interactive workspace operator can send a multipart `POST` to
`/api/v1/campaigns/{campaign_id}/contacts/import/preview` with a
`file` and a JSON `mapping` field. The mapping must name the phone
column and may name a separate name column, for example
`{"phone":"Contact number","name":"Name"}`. Headers are matched without
regard to casing or surrounding whitespace. The preview accepts UTF-8
CSV (including a BOM) and up to 5,000 nonblank records. The entire
multipart request body, including form fields and multipart framing,
is limited to 2,000,000 bytes before form parsing. This applies
whether the client supplies an accurate Content-Length or not.

The response gives disjoint contact-level counts and up to 30 issue
codes with CSV record numbers (the header is record 1). It does not echo
cell values, write contacts, change consent, queue dispatch, or place
calls. Regular session and API-key authentication may still update
access timestamps; preview does not create an automation audit event.
It uses the current workspace's DNC entries, contacts on this
campaign, and existing campaign-level consent evidence for new contacts.
Lookups stream the scoped campaign contacts and workspace DNC list so
legacy-formatted numbers are not missed. The upload limit bounds input
parsing, not the number of stored rows examined; lookup time can grow
with large workspaces.
Passing these checks does not grant permission to dial or reserve
capacity. Recheck eligibility in the actual dispatch workflow.

The existing CSV import endpoint is unchanged and uses its original
header aliases. If `legacy_import_matches_mapping` is false, relabel the
CSV columns before using that importer. A true flag means the columns
agree, not that the two endpoints perform identical validation.

## Knowledge ingestion

All paths below have the `/api/v1` prefix and require workspace authentication.

| Method | Path | Behavior |
| --- | --- | --- |
| GET / POST | `/knowledge/documents` | List sources / accept a text source and return `{document, job}` (202) |
| POST | `/knowledge/documents/upload` | Persist a private upload and return `{document, job}` (202) |
| PATCH | `/knowledge/documents/{id}` | Update metadata/content/URL and return `{document, job}` |
| POST | `/knowledge/documents/{id}/reindex` | Queue a rebuild; return `{document, job}` (202) |
| GET | `/knowledge/jobs` | List workspace jobs (`document_id`, `status` filters) |
| GET | `/knowledge/jobs/{id}` | Read one workspace job |
| POST | `/knowledge/jobs/{id}/retry` | Retry a failed retryable job (202) |

Document `status` describes index availability (`indexed` / `processing` / `failed`);
`latest_job` carries queued/running/completed/failed and the safe error. Uploads, URL fetches
and chunking run in the Celery worker, not in the request. Accepted work is persisted in the
database before dispatch; Redis messages contain only job/workspace IDs. A failed rebuild
leaves the prior chunks and `indexed` status in place. Upload sources live in the private
`ONEONE_KNOWLEDGE_STORAGE_DIR` and are not publicly served.

Development requires Redis (`ONEONE_REDIS_URL`) and a Linux worker process. Prefer the
Compose `knowledge-worker` and `knowledge-recovery` services on Windows. For a Linux
backend environment:

```sh
uv run celery -A app.celery_app:celery_app worker --loglevel=INFO --queues=knowledge
uv run python -m app.knowledge_jobs recover --loop
```

The API still accepts submissions when the worker or broker is down; the job stays queued
until the worker/recovery loop can publish it. Use `uv run python -m app.knowledge_jobs
cleanup` to remove terminal jobs and retained failed-upload sources past
`ONEONE_KNOWLEDGE_JOB_RETENTION_DAYS`. Do not point storage at a shared or public directory,
and back up the database and storage together. See [operating notes](../docs/operations.md).

## Runtime protocol

Compose routes browser audio through private `voice-worker-a` and `voice-worker-b`
services. Set an independent random `ONEONE_VOICE_WORKER_SECRET` in `.env`, then apply
`alembic upgrade head` before starting the updated services. The worker image builds
with `INSTALL_AUDIO=true` and the locked `audio` dependency extra (Pipecat 1.14).
Development outside Compose can run `uv run --extra audio python -m app.voice_worker`
with Redis, the service secret, a unique worker ID and an advertised private WebSocket URL.
Enable gateway routing with `ONEONE_VOICE_WORKER_ENABLED=true` in that environment.
Run `python -m app.voice_recovery --loop` for abandoned-session cleanup.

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

Voice workers and durable knowledge jobs are described above. Licensing admission
remains to be implemented. Immutable releases and per-session configuration snapshots
are implemented. Interruption reconciliation of exactly what
was heard still needs real playback measurements; transcript text is not proof of audio
delivery. Preview sockets have a 15-minute bound. Local audio requires explicit opt-in.

Call/recording/carrier endpoints remain partial; refer to the root capability matrix.
OpenAPI is available at `/docs` on the private backend. `/healthz` and `/metrics` are
management endpoints and are not routed through the public Caddy configuration.
