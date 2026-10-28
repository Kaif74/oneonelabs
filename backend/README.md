# OneOne Labs API

FastAPI service backing the OneOne Labs frontend. Agents, conversations, knowledge,
tools, the text/audio runtime, telephony, tests/evals, channels, outbound campaigns,
analytics, and signed webhooks are implemented. Authentication, workspace tenancy, and
role-based access are enforced across every data route; SQLite and PostgreSQL/pgvector
are both supported.

## Run

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

- API: http://localhost:8000
- OpenAPI: http://localhost:8000/docs
- Health: http://localhost:8000/healthz

SQLite is the default (`backend/oneone.db`) and demo agents, conversations, knowledge
documents, tools, tool-call history, phone numbers, calls, tests, test-run evidence,
channel deployments, outbound campaigns, do-not-call entries, analytics rollups, and
webhook endpoints/deliveries are seeded on first start. Two workspaces, three users,
and their memberships are seeded as well. Override with `ONEONE_DATABASE_URL`, and turn
seeding off with `ONEONE_SEED_DEMO_DATA=false`.

### PostgreSQL + pgvector

Point `ONEONE_DATABASE_URL` at a Postgres database with the `vector` extension available
and run the migration:

```bash
docker run -d --name oneone-pg -e POSTGRES_PASSWORD=oneone -e POSTGRES_USER=oneone \
  -e POSTGRES_DB=oneone -p 5433:5432 pgvector/pgvector:pg17

cd backend
$env:ONEONE_DATABASE_URL="postgresql+psycopg://oneone:oneone@127.0.0.1:5433/oneone"
uv run alembic upgrade head
uv run uvicorn app.main:app --port 8000
```

`alembic upgrade head` creates the schema, the `vector` extension, and the HNSW cosine
index on `knowledge_chunks.embedding`. The app also bootstraps the extension and index on
startup when the database user may create extensions. Embeddings default to a
deterministic 768-dimension local hasher; set `ONEONE_EMBEDDING_BASE_URL`,
`ONEONE_EMBEDDING_MODEL`, and `ONEONE_EMBEDDING_API_KEY` to use an OpenAI-compatible
embedding provider instead.

### Authentication

The API seeds three demo accounts, all with password `oneone-demo`:

| Account | Email | Access |
| --- | --- | --- |
| Demo owner | `inni@oneonelabs.dev` | Owner of Inni's workspace, admin of Acme Support |
| Demo viewer | `viewer@oneonelabs.dev` | Read-only member of Inni's workspace |
| Acme owner | `maya@acme.com` | Owner of the empty Acme Support workspace |

Sessions are stored as SHA-256 hashes in `auth_sessions` and delivered as the HttpOnly
`oneone_session` cookie; bearer tokens and `oneone_sk_` API keys are also accepted.
`ONEONE_AUTH_REQUIRED=false` keeps the anonymous demo principal for local UI work; set it
to `true` to require auth. Data routes run through a tenant-scoped session that filters
every table with a `workspace_id` and rejects cross-workspace writes. Roles are owner,
admin, member, and viewer; viewer is read-only.

Webhook execution accepts private/loopback destinations by default so local endpoints
work in development. Set `ONEONE_ALLOW_PRIVATE_WEBHOOKS=false` outside development.
Auth secrets are stored in SQLite for this prototype; move them to a KMS or vault
before production use.

## Test

```bash
uv run pytest
uv run ruff check .
```

Tests use an in-memory SQLite database and do not touch the development data.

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
the default; both providers are local, so no API key is required. Check readiness with
`GET /api/v1/runtime/status` (`audio_available`, `audio_transport`, `stt_provider`,
`tts_provider`).

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/v1/auth/register` | Create a user and an owned workspace |
| POST | `/api/v1/auth/login` | Start a session and set the HttpOnly cookie |
| POST | `/api/v1/auth/logout` | Revoke the current session |
| GET | `/api/v1/auth/me` | Current user, workspace, role, and memberships |
| GET | `/api/v1/auth/workspaces` | List the caller's workspaces |
| POST | `/api/v1/auth/workspaces` | Create a workspace owned by the caller |
| POST | `/api/v1/auth/workspace` | Switch the active workspace |
| GET | `/api/v1/auth/members` | List workspace members |
| POST | `/api/v1/auth/members` | Add a member by email |
| PATCH | `/api/v1/auth/members/{id}` | Change a member's role |
| DELETE | `/api/v1/auth/members/{id}` | Remove a member |
| GET | `/api/v1/auth/api-keys` | List workspace API keys |
| POST | `/api/v1/auth/api-keys` | Create a key; the secret is returned once |
| DELETE | `/api/v1/auth/api-keys/{id}` | Revoke an API key |
| GET | `/api/v1/agents` | List/filter agents (`status`, `q`, `limit`, `offset`) |
| POST | `/api/v1/agents` | Create an agent (slug id optional) |
| GET | `/api/v1/agents/{id}` | Agent detail |
| PATCH | `/api/v1/agents/{id}` | Update config/setup |
| DELETE | `/api/v1/agents/{id}` | Delete agent and its conversations |
| POST | `/api/v1/agents/{id}/duplicate` | Copy as a draft with metrics reset |
| GET | `/api/v1/conversations` | List/filter (`agent_id`, `channel`, `sentiment`, `q`) |
| POST | `/api/v1/conversations` | Ingest a completed or in-progress conversation |
| GET | `/api/v1/conversations/{id}` | Transcript, evaluation, and metadata |
| PATCH | `/api/v1/conversations/{id}` | Update outcome, tags, transcript, evaluation |
| DELETE | `/api/v1/conversations/{id}` | Remove a conversation |
| GET | `/api/v1/knowledge/documents` | List/filter documents (`agent_id`, `status`, `q`) |
| POST | `/api/v1/knowledge/documents` | Create a document and index its chunks |
| GET | `/api/v1/knowledge/documents/{id}` | Document metadata plus full content |
| PATCH | `/api/v1/knowledge/documents/{id}` | Update metadata/content (reindexes on content change) |
| DELETE | `/api/v1/knowledge/documents/{id}` | Delete a document and its chunks |
| POST | `/api/v1/knowledge/documents/{id}/reindex` | Rebuild chunks for a document |
| GET | `/api/v1/knowledge/documents/{id}/chunks` | List indexed chunks in order |
| POST | `/api/v1/knowledge/search` | Cited retrieval (`query`, optional `agent_id`, `top_k`) |
| GET | `/api/v1/knowledge/stats` | Document/chunk/token totals by status |
| GET | `/api/v1/tools` | List/filter tools (`kind`, `status`, `agent_id`, `q`) |
| POST | `/api/v1/tools` | Create a webhook or built-in tool |
| GET | `/api/v1/tools/{id}` | Tool definition (secrets and sensitive headers redacted) |
| PATCH | `/api/v1/tools/{id}` | Update endpoint, schema, auth, limits, or status |
| DELETE | `/api/v1/tools/{id}` | Delete a tool and its call history |
| PUT | `/api/v1/tools/{id}/agents` | Replace the tool's agent assignments |
| POST | `/api/v1/tools/{id}/test` | Validate arguments and execute; records the call |
| GET | `/api/v1/tools/{id}/calls` | Call history for one tool |
| GET | `/api/v1/tools/calls` | Workspace call log (`tool_id`, `status`, `agent_id`, `conversation_id`) |
| GET | `/api/v1/tools/stats` | Tool/call totals, success rate, latency, last 24 h |
| GET | `/api/v1/runtime/status` | Runtime engine, provider, transport, and session counts |
| POST | `/api/v1/runtime/sessions` | Start a runtime session and mirroring conversation |
| GET | `/api/v1/runtime/sessions` | List sessions (`agent_id`, `status`) |
| GET | `/api/v1/runtime/sessions/{id}` | Session metadata plus live transcript |
| POST | `/api/v1/runtime/sessions/{id}/messages` | Send caller text; returns reply, citations, tool calls |
| POST | `/api/v1/runtime/sessions/{id}/end` | End the session and finalize the conversation |
| WS | `/api/v1/runtime/sessions/{id}/stream` | Streaming text protocol (`oneone.runtime.v1`) |
| WS | `/api/v1/runtime/sessions/{id}/audio` | PCM16 audio protocol (Pipecat pipeline) |
| GET | `/api/v1/telephony/numbers` | List/filter numbers (`provider`, `status`, `agent_id`, `q`) |
| POST | `/api/v1/telephony/numbers` | Provision a number record (demo or BYOK carrier) |
| GET | `/api/v1/telephony/numbers/{id}` | Number detail (SIP secrets redacted) |
| PATCH | `/api/v1/telephony/numbers/{id}` | Update label, status, carrier config, routing |
| DELETE | `/api/v1/telephony/numbers/{id}` | Release a number and its call history |
| PUT | `/api/v1/telephony/numbers/{id}/agent` | Attach or detach an agent |
| POST | `/api/v1/telephony/numbers/{id}/test-call` | Log a simulated outbound test call |
| GET | `/api/v1/telephony/calls` | Call log (`phone_number_id`, `agent_id`, `direction`, `status`, `q`) |
| POST | `/api/v1/telephony/calls` | Record an inbound/outbound call |
| GET | `/api/v1/telephony/calls/{id}` | Call detail |
| GET | `/api/v1/telephony/stats` | Number, call, connect-rate, duration, and cost totals |
| GET | `/api/v1/telephony/carriers` | Twilio/Telnyx/SIP carrier mode and connection state |
| GET | `/api/v1/tests` | List/filter tests (`agent_id`, `type`, `status`, `q`) |
| POST | `/api/v1/tests` | Create a test with caller turns, criteria, guardrails, tools |
| GET | `/api/v1/tests/stats` | Suite, status, 7-day run, pass-rate, and latency totals |
| GET | `/api/v1/tests/runs` | Run history (`test_id`, `agent_id`, `status`) |
| POST | `/api/v1/tests/run` | Batch run; failing and unrun tests by default (max 50) |
| GET | `/api/v1/tests/{id}` | Test detail |
| PATCH | `/api/v1/tests/{id}` | Update scenario, criteria, guardrails, tools, or enabled |
| DELETE | `/api/v1/tests/{id}` | Delete a test and its runs |
| POST | `/api/v1/tests/{id}/run` | Run one test and return checks plus transcript |
| GET | `/api/v1/tests/{id}/runs` | Runs for one test |
| GET | `/api/v1/channels` | List/filter deployments (`kind`, `status`, `agent_id`, `q`) |
| POST | `/api/v1/channels` | Add a channel deployment and assign an agent |
| GET | `/api/v1/channels/stats` | Channel status, 24-hour traffic, and weighted first response |
| GET | `/api/v1/channels/{id}` | Channel deployment detail |
| PATCH | `/api/v1/channels/{id}` | Update name, agent, status, greeting, domains, or config |
| DELETE | `/api/v1/channels/{id}` | Remove a channel deployment |
| GET | `/api/v1/campaigns` | List/filter campaigns (`status`, `agent_id`, `q`) |
| POST | `/api/v1/campaigns` | Create a campaign with contacts, window, and retries |
| GET | `/api/v1/campaigns/stats` | Campaign status, audience, connect-rate, and DNC totals |
| GET | `/api/v1/campaigns/dnc` | List do-not-call entries |
| POST | `/api/v1/campaigns/dnc` | Add a do-not-call entry |
| DELETE | `/api/v1/campaigns/dnc/{id}` | Remove a do-not-call entry |
| GET | `/api/v1/campaigns/{id}` | Campaign detail |
| PATCH | `/api/v1/campaigns/{id}` | Update audience, window, retries, or consent |
| DELETE | `/api/v1/campaigns/{id}` | Delete a campaign |
| POST | `/api/v1/campaigns/{id}/pause` | Pause a running campaign |
| POST | `/api/v1/campaigns/{id}/resume` | Start or resume a campaign |
| POST | `/api/v1/campaigns/{id}/duplicate` | Copy a campaign as a fresh draft |
| POST | `/api/v1/campaigns/{id}/dial` | Simulate the next dial and log a telephony call |
| GET | `/api/v1/campaigns/{id}/calls` | Recent calls logged by the campaign |
| GET | `/api/v1/analytics/overview` | Workspace analytics (`days`, 1–90) |
| GET | `/api/v1/analytics/timeseries` | Series and stat cards (`days`, optional `agent_id`) |
| GET | `/api/v1/analytics/agents` | Per-agent analytics for the workspace |
| GET | `/api/v1/analytics/agents/{agent_id}` | Agent analytics, outcomes, cost, and latency |
| GET | `/api/v1/analytics/health` | Analytics module health |
| GET | `/api/v1/webhooks/events` | Webhook event catalog |
| GET | `/api/v1/webhooks/stats` | Endpoint, delivery, success, and failing totals |
| GET | `/api/v1/webhooks/signing-secret` | Workspace signing secret |
| POST | `/api/v1/webhooks/signing-secret/rotate` | Rotate the workspace signing secret |
| GET | `/api/v1/webhooks` | List endpoints (`status`, `q`) |
| POST | `/api/v1/webhooks` | Add an endpoint and subscribe it to events |
| GET | `/api/v1/webhooks/{id}` | Endpoint detail with 7-day health |
| PATCH | `/api/v1/webhooks/{id}` | Update URL, events, description, status, or retries |
| DELETE | `/api/v1/webhooks/{id}` | Remove an endpoint and its delivery history |
| POST | `/api/v1/webhooks/{id}/test` | Send a signed `webhook.test` delivery |
| GET | `/api/v1/webhooks/{id}/deliveries` | Delivery history (`limit`, `offset`) |
| POST | `/api/v1/webhooks/{id}/deliveries` | Send a custom test payload |

Tool definitions carry a JSON Schema in `parameters`. Arguments are validated before
execution, path placeholders like `{guest_id}` are URL-encoded, and `GET`/`DELETE`
arguments become query parameters while `POST`/`PUT`/`PATCH` arguments become a JSON
body. Failures are recorded with the HTTP status, attempt count, latency, and error, and
`max_retries` retries 5xx responses and transport errors with exponential backoff.
`transfer_to_human`, `end_call`, and `detect_voicemail` execute locally and return a
structured action for the future Pipecat runtime.

## Runtime

The runtime is a text/WebSocket control plane for the live preview. Creating a session
creates a mirroring conversation, seeds it with the agent's first message, and exposes
the transcript through the normal conversations API. Caller messages retrieve knowledge
with citations, run matching built-in tools, and return a reply.

By default replies are deterministic and grounded only in retrieved knowledge, so no
API key is needed. Set an OpenAI-compatible provider to use a hosted model; a provider
failure is reported in `provider_error` and the reply falls back to the local path:

```bash
ONEONE_LLM_BASE_URL=https://api.openai.com/v1
ONEONE_LLM_MODEL=gpt-4o-mini
ONEONE_LLM_API_KEY=sk-...
```

The WebSocket sends JSON text frames:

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

The runtime reply stage calls the same `process_message` used by the text transport, so
audio sessions mirror conversations, retrieve cited knowledge, and execute tools. JSON
events share the text contract and add audio-specific messages:

| Direction | Event / frame | Payload |
| --- | --- | --- |
| client | binary | PCM16 mono 16 kHz microphone audio |
| server | binary | PCM16 mono 16 kHz reply audio |
| server | `audio.ready` | `format`, `sample_rate`, session, STT/TTS providers |
| server | `transcript.user` | final Whisper transcript |
| client | `user_message` | optional typed text, answered with speech |
| server | `assistant.started` / `.delta` / `.completed` | same as the text protocol |
| server | `audio.started` / `audio.completed` | playback boundaries |
| client | `end`, `ping` | finalize session / keepalive |

The first message is spoken automatically when a fresh session connects. If the optional
audio extra, ffmpeg, or the model is missing, the route returns an `error` event and
closes with code 4403; the text transport continues to work.

Knowledge retrieval is hybrid: lexical TF-IDF-style scoring over paragraph chunks plus
cosine similarity over 768-dimension chunk embeddings. SQLite stores embeddings as JSON;
Postgres stores them in a pgvector column with an HNSW cosine index. The embedding
provider defaults to a local deterministic hasher, so semantic search works without an
API key.

## Tests & evals

Suites live in `/api/v1/tests`. A test stores ordered caller turns, success criteria
(use `|` for alternatives), forbidden phrases, expected tools, and a scenario/tool/
guardrail type. Running a test replays the turns through the same knowledge retrieval,
deterministic reply path, built-in tool triggers, and optional LLM provider fallback as
the runtime, then stores per-check results, latency, and the full transcript. A test
passes only when every check passes (score 100); status is `passed`, `failed`, or
`not_run`, and `pass_rate` is cumulative across runs.

`POST /tests/run` runs up to 50 enabled tests. By default `only_failing=true`, which
includes tests that have never run; pass `only_failing=false` to rerun the whole suite,
and filter with `agent_id` or `type`. Eight seeded tests cover hotel, lead qualification,
and support scenarios, with six stored run records for the latest evaluated tests. Checks
are deterministic keyword, forbidden-phrase, and expected-tool assertions; LLM-as-judge
scoring is a future module.

## Telephony

Numbers, agent assignment, carrier metadata, and the call log live in SQLite and are
served by `/api/v1/telephony`. The module defaults to **demo mode**: buying a number
creates a provisioning record and `POST /numbers/{id}/test-call` logs a completed
outbound call without dialing a carrier.

Carrier credentials are optional and read from the environment:

```bash
ONEONE_TWILIO_ACCOUNT_SID=AC...
ONEONE_TWILIO_AUTH_TOKEN=...
ONEONE_TELNYX_API_KEY=...
```

`GET /telephony/carriers` reports `Twilio`/`Telnyx` as `byok` when credentials are
present and `demo` otherwise; a SIP trunk with `sip_uri` set reports `live`. No live
dialing or carrier provisioning is performed yet. `sip_secret` and secret-like keys in
`carrier_config` are never returned — responses expose `has_sip_secret` and `••••`
placeholders instead. Releasing a number deletes its calls, and inbound call records
increment the number's rolling `inbound` counter used by the 7-day stats.

## Outbound campaigns

Campaigns live in `/api/v1/campaigns`. Each record carries an agent, status (`draft`,
`scheduled`, `running`, `paused`, `completed`), audience size, progress, connected count,
connect rate, meetings booked, start date, calling window, retry delays, consent state,
and last DNC sync. Status transitions are explicit endpoints: `pause` only accepts a
running campaign, while `resume` starts a paused, scheduled, or draft campaign and
rejects campaigns with no remaining contacts. `duplicate` creates a fresh draft with the
same agent, audience, and calling rules.

`POST /campaigns/{id}/dial` simulates one dial on a running campaign. It picks an active
number, deterministically produces a connected, voicemail, or missed outcome from the
campaign's connect rate, writes a telephony `Call` row, updates progress/connected/
meetings, and marks the campaign complete when the audience is exhausted. Campaign calls
are linked through the call summary prefix `Outbound campaign [id]`, so the existing call
log and telephony stats stay in sync without a schema migration.

The do-not-call list is stored in `do_not_call_entries` and served under
`/campaigns/dnc`; entries are unique by phone and campaign stats expose the current count.
Four campaigns and four DNC entries are seeded to mirror the frontend.

## Channels

Channel deployments live in `/api/v1/channels`. Each record carries a kind (`web`,
`phone`, `whatsapp`, `sms`, `slack`, `email`, `telegram`, `teams`), status (`live`,
`setup`, `paused`), assigned agent, greeting, allowed domains, free-form config, uptime,
error rate, and 24-hour traffic. `GET /channels/stats` sums conversations and computes
the traffic-weighted average first-response time across channels with traffic. Five
seeded deployments mirror the frontend: web, inbound phone, WhatsApp (setup), SMS
(paused), and Slack.

## Analytics

Analytics is computed from `AnalyticsDaily` rollups plus live conversations in the window.
`GET /analytics/overview` returns summary deltas, a daily series, stat cards, per-agent
rows, outcomes, sentiment, topics, and recent evaluations. `GET /analytics/agents/{id}`
adds cost slices and a latency budget. Previous-window snapshots drive the deltas.

Outcome counts are scaled to the rollup conversation total so the donut segments sum to
the headline count. Telephony cost is added only for calls without a `conversation_id`,
so a call linked to a conversation is not counted twice. Seven days of rollups are
seeded for the four demo agents.

## Webhooks

Endpoints live in `/api/v1/webhooks` and share a workspace-level signing secret stored in
`AppSetting`. Deliveries POST a JSON envelope (`id`, `type`, `created`, `data`) with
`X-OneOne-Signature: t=<unix>,v1=<hex HMAC-SHA256>` over `<t>.<body>`, a 2-second
timeout, and per-endpoint retries with exponential backoff. `GET /webhooks/{id}/deliveries`
returns the stored status, HTTP code, attempts, latency, response body, and error.

The event catalog covers conversation start/end, tool success/failure, channel creation,
campaign completion, test failure, and contact creation. The runtime, tool executor,
channel route, and campaign dialer emit events after the corresponding change. Health is
`failing` when an endpoint's 7-day success rate is below 90%; `POST /webhooks/{id}/test`
forces a delivery even when the endpoint is paused. Rotating the secret updates every
endpoint because the secret is workspace-level, so update receivers before the next
delivery.

## Layout

```
app/
  main.py              App factory, CORS, lifespan
  models.py            SQLModel tables (Agent, Conversation, KnowledgeDocument, KnowledgeChunk, Tool, ToolCall, RuntimeSession, PhoneNumber, Call, AgentTest, TestRun, ChannelDeployment, OutboundCampaign, DoNotCallEntry, AnalyticsDaily, WebhookEndpoint, WebhookDelivery, AppSetting, User, Workspace, WorkspaceMember, AuthSession, ApiKey)
  schemas.py           Request/response contracts
  services.py          Slug/id generation, metric/setup defaults
  auth.py              Password hashing, sessions, API keys, roles, auth seeding
  embeddings.py        Local hashed embeddings + optional remote provider
  knowledge.py         Chunking, tokenization, hybrid retrieval
  tools.py             Schema validation, webhook execution, retries, built-ins
  runtime.py           Session lifecycle, grounded replies, citations, streaming
  evals.py             Scenario replay, checks, run persistence, pass rates
  analytics.py         Daily rollups, window metrics, outcomes, cost, latency
  webhooks.py          Event catalog, HMAC signing, delivery, retries, emission
  audio.py             ffmpeg Whisper STT and Flite TTS helpers
  audio_pipeline.py    Pipecat VAD/STT/reply/TTS processors and lifecycle
  seed.py              Demo data mirroring the frontend
  core/config.py       ONEONE_* settings
  core/db.py           Engine, tenant-scoped session, seeding, Postgres bootstrap
  api/routes/auth.py
  api/routes/agents.py
  api/routes/analytics.py
  api/routes/campaigns.py
  api/routes/channels.py
  api/routes/conversations.py
  api/routes/knowledge.py
  api/routes/runtime.py
  api/routes/telephony.py
  api/routes/tests.py
  api/routes/tools.py
  api/routes/webhooks.py
migrations/            Alembic environment and initial schema
tests/
```

## Next

1. Real Twilio/Telnyx provisioning and dialing behind the existing telephony contracts.
2. LLM-as-judge scoring and publish-gate regression rules on top of test runs.
3. Move tool auth secrets into a vault and add per-conversation tool budgets.
4. Optional BYOK STT/TTS providers alongside the local audio pipeline.
