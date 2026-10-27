# OneOne Labs API

FastAPI service backing the OneOne Labs frontend. Agents, conversations, knowledge,
and tools are implemented; telephony and the Pipecat runtime follow.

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

Tool definitions carry a JSON Schema in `parameters`. Arguments are validated before
execution, path placeholders like `{guest_id}` are URL-encoded, and `GET`/`DELETE`
arguments become query parameters while `POST`/`PUT`/`PATCH` arguments become a JSON
body. Failures are recorded with the HTTP status, attempt count, latency, and error, and
`max_retries` retries 5xx responses and transport errors with exponential backoff.
`transfer_to_human`, `end_call`, and `detect_voicemail` execute locally and return a
structured action for the future Pipecat runtime.

Knowledge retrieval is currently lexical (TF-IDF-style scoring over paragraph
chunks). The chunk and citation contracts stay the same when pgvector semantic
retrieval replaces the scorer in the Postgres pass.

## Layout

```
app/
  main.py              App factory, CORS, lifespan
  models.py            SQLModel tables (Agent, Conversation, KnowledgeDocument, KnowledgeChunk, Tool, ToolCall)
  schemas.py           Request/response contracts
  services.py          Slug/id generation, metric/setup defaults
  knowledge.py         Chunking, tokenization, lexical retrieval
  tools.py             Schema validation, webhook execution, retries, built-ins
  seed.py              Demo data mirroring the frontend
  core/config.py       ONEONE_* settings
  core/db.py           Engine, session, table creation
  api/routes/agents.py
  api/routes/conversations.py
  api/routes/knowledge.py
  api/routes/tools.py
tests/
```

## Next

1. Wire the frontend to this API behind a mock fallback.
2. Pipecat voice pipeline and WebSocket transport.
3. Telephony, tests, analytics, and webhooks.
4. PostgreSQL + pgvector for semantic retrieval and migrations.
5. Move tool auth secrets into a vault and add per-conversation tool budgets.
