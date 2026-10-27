# OneOne Labs API

FastAPI service backing the OneOne Labs frontend. Agents, conversations, knowledge,
tools, and the text/audio runtime are implemented; telephony follows.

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
documents, tools, and tool-call history are seeded on first start. Override with
`ONEONE_DATABASE_URL`, and turn seeding off with `ONEONE_SEED_DEMO_DATA=false`.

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

Knowledge retrieval is currently lexical (TF-IDF-style scoring over paragraph
chunks). The chunk and citation contracts stay the same when pgvector semantic
retrieval replaces the scorer in the Postgres pass.

## Layout

```
app/
  main.py              App factory, CORS, lifespan
  models.py            SQLModel tables (Agent, Conversation, KnowledgeDocument, KnowledgeChunk, Tool, ToolCall, RuntimeSession)
  schemas.py           Request/response contracts
  services.py          Slug/id generation, metric/setup defaults
  knowledge.py         Chunking, tokenization, lexical retrieval
  tools.py             Schema validation, webhook execution, retries, built-ins
  runtime.py           Session lifecycle, grounded replies, citations, streaming
  audio.py             ffmpeg Whisper STT and Flite TTS helpers
  audio_pipeline.py    Pipecat VAD/STT/reply/TTS processors and lifecycle
  seed.py              Demo data mirroring the frontend
  core/config.py       ONEONE_* settings
  core/db.py           Engine, session, table creation
  api/routes/agents.py
  api/routes/conversations.py
  api/routes/knowledge.py
  api/routes/runtime.py
  api/routes/tools.py
tests/
```

## Next

1. Telephony, tests, analytics, and webhooks.
2. PostgreSQL + pgvector for semantic retrieval and migrations.
3. Move tool auth secrets into a vault and add per-conversation tool budgets.
4. Optional BYOK STT/TTS providers alongside the local audio pipeline.
