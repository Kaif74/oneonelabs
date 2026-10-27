# OneOne Labs API

FastAPI service backing the OneOne Labs frontend. Agents, conversations, and
knowledge are implemented; tools, telephony, and the Pipecat runtime follow.

## Run

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
```

- API: http://localhost:8000
- OpenAPI: http://localhost:8000/docs
- Health: http://localhost:8000/healthz

SQLite is the default (`backend/oneone.db`) and the demo agents, conversations, and
knowledge documents are seeded on first start. Override with `ONEONE_DATABASE_URL`,
and turn seeding off with `ONEONE_SEED_DEMO_DATA=false`.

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

Knowledge retrieval is currently lexical (TF-IDF-style scoring over paragraph
chunks). The chunk and citation contracts stay the same when pgvector semantic
retrieval replaces the scorer in the Postgres pass.

## Layout

```
app/
  main.py              App factory, CORS, lifespan
  models.py            SQLModel tables (Agent, Conversation, KnowledgeDocument, KnowledgeChunk)
  schemas.py           Request/response contracts
  services.py          Slug/id generation, metric/setup defaults
  knowledge.py         Chunking, tokenization, lexical retrieval
  seed.py              Demo data mirroring the frontend
  core/config.py       ONEONE_* settings
  core/db.py           Engine, session, table creation
  api/routes/agents.py
  api/routes/conversations.py
  api/routes/knowledge.py
tests/
```

## Next

1. Wire the frontend to this API behind a mock fallback.
2. Tools and typed webhook execution.
3. Pipecat voice pipeline and WebSocket transport.
4. Telephony, tests, analytics, and webhooks.
5. PostgreSQL + pgvector for semantic retrieval and migrations.
