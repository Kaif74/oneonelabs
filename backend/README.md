# OneOne Labs API

FastAPI service backing the OneOne Labs frontend. Every module is API-backed: agents,
conversations, knowledge, tools, runtime, telephony, tests/evals, channels, outbound
campaigns, analytics, webhooks, guardrails, procedures, versions, workflow, end users,
issues, integrations, and voices. Authentication, workspace tenancy, and role-based access
are enforced on every data route. SQLite and PostgreSQL/pgvector are both supported.

## Run

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

- API: http://localhost:8000
- OpenAPI: http://localhost:8000/docs
- Health: http://localhost:8000/healthz

Create `backend/.env` (see the root [`.env.example`](../.env.example)):

```bash
ONEONE_ENVIRONMENT=development
ONEONE_DATABASE_URL=sqlite:///./oneone-dev.db
ONEONE_SECRET_KEY=<at-least-32-random-characters>
ONEONE_FRONTEND_URL=http://localhost:3000
ONEONE_BOOTSTRAP_EMAIL=owner@example.com
ONEONE_BOOTSTRAP_PASSWORD=<a-strong-password>
ONEONE_BOOTSTRAP_WORKSPACE_NAME=Workspace
```

SQLite is the zero-config development default. No demo data is seeded at runtime; the
first owner is created from the bootstrap variables when the users table is empty. The
`app/seed.py` fixtures are used by tests only.

## PostgreSQL + pgvector

Point `ONEONE_DATABASE_URL` at a Postgres database and run the migration:

```bash
docker run -d --name oneone-pg -e POSTGRES_PASSWORD=oneone -e POSTGRES_USER=oneone \
  -e POSTGRES_DB=oneone -p 5433:5432 pgvector/pgvector:pg17

cd backend
$env:ONEONE_DATABASE_URL="postgresql+psycopg://oneone:oneone@127.0.0.1:5433/oneone"
uv run alembic upgrade head
uv run uvicorn app.main:app --port 8000
```

`alembic upgrade head` creates the schema, the `vector` extension, and the HNSW cosine
index on `knowledge_chunks.embedding`. In production set
`ONEONE_AUTO_CREATE_TABLES=false` so migrations own the schema; the Docker entrypoint
runs `alembic upgrade head` before starting Uvicorn.

Set `ONEONE_EMBEDDING_BASE_URL`, `ONEONE_EMBEDDING_MODEL`, and
`ONEONE_EMBEDDING_API_KEY` to use an OpenAI-compatible embedding provider. Without one,
retrieval is lexical-only.

## Authentication

There are no demo accounts. The first owner is bootstrapped from the environment:

```bash
ONEONE_BOOTSTRAP_EMAIL=owner@example.com
ONEONE_BOOTSTRAP_PASSWORD=<a-strong-password>
ONEONE_BOOTSTRAP_WORKSPACE_NAME=Workspace
```

`POST /auth/register` returns `403` unless `ONEONE_REGISTRATION_ENABLED=true`. Everyone
else joins through an invitation created by an owner or admin.

- Passwords require 12+ characters and three of four character classes, and are checked
  against a common-password blocklist.
- Invitations use a single-use `oneone_inv_` token, hashed at rest, with a 72-hour TTL.
- Sessions are stored as SHA-256 hashes in `auth_sessions` and delivered as the HttpOnly
  `oneone_session` cookie; bearer tokens and `oneone_sk_` API keys are also accepted.
- Roles are owner, admin, member, and viewer. Viewer is read-only; only owners can grant
  ownership, and the last owner cannot be removed.
- Login throttling uses an in-process sliding window. Run a single replica or move the
  limiter to shared storage before scaling horizontally.
- Integration credentials are encrypted with a Fernet key derived from
  `ONEONE_SECRET_KEY`. Rotating the key invalidates sessions and makes stored credentials
  unreadable.

Webhook execution rejects private/loopback destinations unless
`ONEONE_ALLOW_PRIVATE_WEBHOOKS=true`.

## Test

```bash
uv run pytest
uv run ruff check app tests
```

Tests use an in-memory SQLite database and never touch development data.

### Audio extra

The text runtime works with the base install. Voice uses Pipecat plus ffmpeg's
`whisper` and `flite` filters:

```bash
cd backend
uv sync --extra audio
mkdir -p models
curl -L -o models/ggml-tiny.en.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin
```

ffmpeg must be on `PATH`. Whisper runs with `use_gpu=false` because the Vulkan path
produced corrupted transcripts on Windows during development. The `slt` Flite voice is
the default. Check readiness with `GET /api/v1/runtime/status`.

## Endpoints

### Auth and workspace

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/v1/auth/register` | Create a user and owned workspace; `403` unless registration is enabled |
| POST | `/api/v1/auth/login` | Start a session and set the HttpOnly cookie |
| POST | `/api/v1/auth/accept-invite` | Accept an invitation and start a session |
| POST | `/api/v1/auth/logout` | Revoke the current session |
| POST | `/api/v1/auth/password` | Change the current password |
| GET | `/api/v1/auth/me` | Current user, workspace, role, and memberships |
| GET | `/api/v1/auth/workspaces` | List the caller's workspaces |
| POST | `/api/v1/auth/workspaces` | Create a workspace owned by the caller |
| POST | `/api/v1/auth/workspace` | Switch the active workspace |
| GET/PATCH | `/api/v1/auth/workspace` | Read or update workspace settings |
| GET | `/api/v1/auth/members` | List workspace members |
| POST | `/api/v1/auth/members` | Invite a member by email |
| PATCH | `/api/v1/auth/members/{id}` | Change a member's role |
| DELETE | `/api/v1/auth/members/{id}` | Remove a member |
| GET | `/api/v1/auth/invitations` | List pending invitations |
| DELETE | `/api/v1/auth/invitations/{id}` | Cancel an invitation |
| GET | `/api/v1/auth/api-keys` | List workspace API keys |
| POST | `/api/v1/auth/api-keys` | Create a key; the secret is returned once |
| DELETE | `/api/v1/auth/api-keys/{id}` | Revoke an API key |

### Agents, versions, workflow

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/agents` | List/filter agents (`status`, `q`, `limit`, `offset`) |
| POST | `/api/v1/agents` | Create an agent; `voice_id` must exist in the catalog |
| GET | `/api/v1/agents/{id}` | Agent detail |
| PATCH | `/api/v1/agents/{id}` | Update config; records a version snapshot |
| DELETE | `/api/v1/agents/{id}` | Delete the agent and its dependencies |
| POST | `/api/v1/agents/{id}/duplicate` | Copy as a draft with metrics reset |
| GET | `/api/v1/agents/{id}/versions` | Version history |
| POST | `/api/v1/agents/{id}/versions` | Create a version snapshot |
| POST | `/api/v1/agents/{id}/versions/{version_id}/restore` | Restore a version |
| GET/PUT | `/api/v1/agents/{id}/workflow` | Read or replace the workflow graph |

### Conversations, end users, issues

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/conversations` | List/filter (`agent_id`, `channel`, `sentiment`, `q`) |
| POST | `/api/v1/conversations` | Ingest a completed or in-progress conversation |
| GET | `/api/v1/conversations/{id}` | Transcript, evaluation, and metadata |
| PATCH | `/api/v1/conversations/{id}` | Update outcome, tags, transcript, or evaluation |
| DELETE | `/api/v1/conversations/{id}` | Remove a conversation |
| GET | `/api/v1/end-users` | List/filter end users |
| POST | `/api/v1/end-users` | Create an end user |
| GET | `/api/v1/end-users/{id}` | End-user detail |
| PATCH | `/api/v1/end-users/{id}` | Update an end user |
| DELETE | `/api/v1/end-users/{id}` | Delete an end user |
| GET | `/api/v1/issues` | List/filter issues |
| GET | `/api/v1/issues/stats` | Issue totals by severity and status |
| POST | `/api/v1/issues` | Create an issue |
| GET/PATCH/DELETE | `/api/v1/issues/{id}` | Read, update, or delete an issue |

### Knowledge and tools

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/knowledge/documents` | List/filter documents (`agent_id`, `status`, `q`) |
| POST | `/api/v1/knowledge/documents` | Create a document and index its chunks |
| GET | `/api/v1/knowledge/documents/{id}` | Document metadata plus full content |
| PATCH | `/api/v1/knowledge/documents/{id}` | Update metadata/content (reindexes on change) |
| DELETE | `/api/v1/knowledge/documents/{id}` | Delete a document and its chunks |
| POST | `/api/v1/knowledge/documents/{id}/reindex` | Rebuild chunks for a document |
| GET | `/api/v1/knowledge/documents/{id}/chunks` | List indexed chunks in order |
| POST | `/api/v1/knowledge/search` | Cited retrieval (`query`, optional `agent_id`, `top_k`) |
| GET | `/api/v1/knowledge/stats` | Document/chunk/token totals by status |
| GET | `/api/v1/tools` | List/filter tools (`kind`, `status`, `agent_id`, `q`) |
| POST | `/api/v1/tools` | Create a webhook or built-in tool |
| GET | `/api/v1/tools/{id}` | Tool definition (secrets redacted) |
| PATCH | `/api/v1/tools/{id}` | Update endpoint, schema, auth, limits, or status |
| DELETE | `/api/v1/tools/{id}` | Delete a tool and its call history |
| PUT | `/api/v1/tools/{id}/agents` | Replace the tool's agent assignments |
| POST | `/api/v1/tools/{id}/test` | Validate arguments and execute; records the call |
| GET | `/api/v1/tools/{id}/calls` | Call history for one tool |
| GET | `/api/v1/tools/calls` | Workspace call log |
| GET | `/api/v1/tools/stats` | Tool/call totals, success rate, latency |

### Runtime

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/runtime/status` | Runtime engine, provider, transport, and session counts |
| POST | `/api/v1/runtime/sessions` | Start a runtime session and mirroring conversation |
| GET | `/api/v1/runtime/sessions` | List sessions (`agent_id`, `status`) |
| GET | `/api/v1/runtime/sessions/{id}` | Session metadata plus live transcript |
| POST | `/api/v1/runtime/sessions/{id}/messages` | Send caller text; returns reply, citations, tool calls |
| POST | `/api/v1/runtime/sessions/{id}/end` | End the session and finalize the conversation |
| WS | `/api/v1/runtime/sessions/{id}/stream` | Streaming text protocol (`oneone.runtime.v1`) |
| WS | `/api/v1/runtime/sessions/{id}/audio` | PCM16 audio protocol (Pipecat pipeline) |

The runtime requires a configured OpenAI-compatible LLM. There is no deterministic
canned-reply fallback: if the provider is unavailable, the request returns an error.
Caller messages retrieve cited knowledge and execute matching tools through tool calling.

### Telephony and campaigns

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/telephony/numbers` | List/filter numbers (`provider`, `status`, `agent_id`, `q`) |
| POST | `/api/v1/telephony/numbers` | Register an owned E.164 number or SIP URI |
| GET/PATCH/DELETE | `/api/v1/telephony/numbers/{id}` | Read, update, or release a number |
| PUT | `/api/v1/telephony/numbers/{id}/agent` | Attach or detach an agent |
| POST | `/api/v1/telephony/numbers/{id}/test-call` | Place a real outbound call (`to_number` required) |
| GET | `/api/v1/telephony/calls` | Call log |
| POST | `/api/v1/telephony/calls` | Record an inbound/outbound call |
| GET | `/api/v1/telephony/calls/{id}` | Call detail |
| GET | `/api/v1/telephony/stats` | Number, call, connect-rate, duration, and cost totals |
| GET | `/api/v1/telephony/carriers` | Twilio/Telnyx/SIP carrier mode and connection state |
| POST | `/api/v1/telephony/twilio/status` | Signature-verified Twilio callback |
| POST | `/api/v1/telephony/telnyx/events` | Signature-verified Telnyx callback |
| GET | `/api/v1/campaigns` | List/filter campaigns (`status`, `agent_id`, `q`) |
| POST | `/api/v1/campaigns` | Create a campaign with contacts, window, and retries |
| GET | `/api/v1/campaigns/stats` | Campaign status, audience, connect-rate, and DNC totals |
| GET/POST | `/api/v1/campaigns/dnc` | List or add do-not-call entries |
| DELETE | `/api/v1/campaigns/dnc/{id}` | Remove a do-not-call entry |
| GET/PATCH/DELETE | `/api/v1/campaigns/{id}` | Read, update, or delete a campaign |
| POST | `/api/v1/campaigns/{id}/pause` | Pause a running campaign |
| POST | `/api/v1/campaigns/{id}/resume` | Start or resume a campaign |
| POST | `/api/v1/campaigns/{id}/duplicate` | Copy a campaign as a fresh draft |
| POST | `/api/v1/campaigns/{id}/dial` | Place a real dial (`to_number` required) |
| GET | `/api/v1/campaigns/{id}/calls` | Recent calls logged by the campaign |

There is no simulated dialing. A dial requires carrier credentials, an active number, an
explicit destination, recorded consent, and DNC clearance.

### Tests, channels, analytics, webhooks

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/tests` | List/filter tests (`agent_id`, `type`, `status`, `q`) |
| POST | `/api/v1/tests` | Create a test with caller turns, criteria, guardrails, tools |
| GET | `/api/v1/tests/stats` | Suite, status, run, pass-rate, and latency totals |
| GET | `/api/v1/tests/runs` | Run history |
| POST | `/api/v1/tests/run` | Batch run; failing and unrun tests by default (max 50) |
| GET/PATCH/DELETE | `/api/v1/tests/{id}` | Read, update, or delete a test |
| POST | `/api/v1/tests/{id}/run` | Run one test; returns checks plus transcript |
| GET | `/api/v1/tests/{id}/runs` | Runs for one test |
| GET | `/api/v1/channels` | List/filter deployments |
| POST | `/api/v1/channels` | Add a channel deployment and assign an agent |
| GET | `/api/v1/channels/stats` | Status, 24-hour traffic, and weighted first response |
| GET/PATCH/DELETE | `/api/v1/channels/{id}` | Read, update, or remove a deployment |
| GET | `/api/v1/analytics/overview` | Workspace analytics (`days`, 1–90) |
| GET | `/api/v1/analytics/timeseries` | Series and stat cards |
| GET | `/api/v1/analytics/agents` | Per-agent analytics |
| GET | `/api/v1/analytics/agents/{id}` | Agent analytics, outcomes, cost, and latency |
| GET | `/api/v1/analytics/health` | Analytics module health |
| GET | `/api/v1/webhooks/events` | Webhook event catalog |
| GET | `/api/v1/webhooks/stats` | Endpoint, delivery, success, and failing totals |
| GET | `/api/v1/webhooks/signing-secret` | Workspace signing secret |
| POST | `/api/v1/webhooks/signing-secret/rotate` | Rotate the workspace signing secret |
| GET/POST | `/api/v1/webhooks` | List or add endpoints |
| GET/PATCH/DELETE | `/api/v1/webhooks/{id}` | Read, update, or remove an endpoint |
| POST | `/api/v1/webhooks/{id}/test` | Send a signed `webhook.test` delivery |
| GET/POST | `/api/v1/webhooks/{id}/deliveries` | Delivery history or custom test payload |

### Guardrails, procedures, integrations, voices

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/api/v1/guardrails` | List or create guardrails |
| PATCH/DELETE | `/api/v1/guardrails/{id}` | Update or delete a guardrail |
| GET/POST | `/api/v1/procedures` | List or create procedures |
| PATCH/DELETE | `/api/v1/procedures/{id}` | Update or delete a procedure |
| GET/POST | `/api/v1/integrations` | List or connect integrations |
| PATCH/DELETE | `/api/v1/integrations/{id}` | Update or remove an integration |
| GET | `/api/v1/voices` | Read-only Flite voice catalog |

Tool definitions carry a JSON Schema in `parameters`. Arguments are validated before
execution, path placeholders like `{guest_id}` are URL-encoded, and `GET`/`DELETE`
arguments become query parameters while `POST`/`PUT`/`PATCH` arguments become a JSON
body. Failures are recorded with the HTTP status, attempt count, latency, and error;
`max_retries` retries 5xx responses and transport errors with exponential backoff.

## Runtime protocols

### Text WebSocket

| Direction | Event | Payload |
| --- | --- | --- |
| server | `session.ready` | `protocol: "oneone.runtime.v1"`, full session |
| client | `user_message` | `text` (1–4000 characters) |
| server | `assistant.started` | — |
| server | `assistant.delta` | incremental `text` chunk |
| server | `assistant.completed` | message, citations, tool calls, provider, status |
| client | `end` | optional `outcome` |
| server | `session.ended` | finalized session |
| client/server | `ping` / `pong` | keepalive |
| server | `error` | `detail` |

Disconnecting the socket ends the session. `end_call` or an explicit `end` also finalize
the conversation, duration, summary, and outcome.

### Audio transport

`WS /runtime/sessions/{id}/audio` accepts raw little-endian PCM16, mono, 16 kHz binary
frames and emits reply audio in the same format. The Pipecat pipeline is:

```
caller PCM -> energy VAD -> Whisper STT -> runtime reply -> Flite TTS -> socket sink
```

If the audio extra, ffmpeg, or the model is missing, the route returns an `error` event
and closes with code 4403; the text transport continues to work.

## Modules

- **Knowledge** — paragraph chunking, lexical scoring, and optional pgvector cosine
  similarity. SQLite stores embeddings as JSON; Postgres uses a `vector(768)` column with
  an HNSW cosine index.
- **Tests & evals** — replays caller turns through the same retrieval, reply, and tool
  path as the runtime, stores per-check results and transcripts, and computes cumulative
  pass rates.
- **Telephony** — number inventory, agent assignment, carrier metadata, real dialing, and
  signature-verified status webhooks. SIP secrets and secret-like config keys are redacted.
- **Campaigns** — explicit status transitions (`draft`, `scheduled`, `running`, `paused`,
  `completed`), calling windows, retries, consent, DNC enforcement, and campaign reports.
- **Channels** — deployments across web, phone, SMS, Slack, email, Telegram, and Teams,
  with agent assignment, greetings, allowed domains, health, and 24-hour traffic stats.
- **Analytics** — daily rollups plus live conversations; previous-window deltas, outcome
  scaling, sentiment, topics, evaluations, cost, and latency.
- **Webhooks** — workspace signing secret, HMAC-SHA256 signatures, per-endpoint retries,
  delivery history, test events, and health.
- **Integrations** — connection records with credentials encrypted at rest.
- **Voices** — the Flite catalog is the source of truth for `voice_id` and display names.

## Layout

```
app/
  main.py              App factory, middleware, lifespan, health check
  models.py            SQLModel tables for every module
  schemas.py           Request/response contracts
  services.py          Slug/id generation, metric/setup defaults
  auth.py              Bootstrap, invitations, sessions, API keys, roles
  security.py          Password policy, rate limiting, Fernet encryption
  embeddings.py        Optional embedding provider
  knowledge.py         Chunking and cited retrieval
  tools.py             Schema validation, webhook execution, retries, built-ins
  runtime.py           Session lifecycle, LLM tool calling, streaming
  evals.py             Scenario replay, checks, run persistence, pass rates
  analytics.py         Daily rollups, window metrics, outcomes, cost, latency
  webhooks.py          Event catalog, HMAC signing, delivery, retries, emission
  carrier.py           Twilio/Telnyx client and webhook verification
  telephony.py         Numbers, calls, carrier dialing, DNC enforcement
  audio.py             ffmpeg Whisper STT and Flite TTS helpers
  audio_pipeline.py    Pipecat VAD/STT/reply/TTS processors and lifecycle
  seed.py              Test fixtures only
  core/config.py       ONEONE_* settings
  core/db.py           Engine, tenant-scoped session, bootstrap
  api/routes/          One router per module
migrations/            Alembic environment and production schema
tests/                 In-memory SQLite API tests
```
