# OneOne Labs

An invite-only workspace for building, testing, and deploying voice and chat agents.
The Next.js frontend and FastAPI backend are fully wired: every screen reads and writes
through the API, with no mock data, demo accounts, or client-side fallbacks. Features
whose external services are not configured (Architect, WhatsApp) are shown as explicitly
unavailable rather than simulated.

- Warm, light, dense operator UI built with Next.js 16, React 19, and Tailwind CSS 4
- Separate workspace and agent scopes, plus a command palette (`⌘K` / `Ctrl+K`)
- Multi-tenant data model with workspace roles and tenant-scoped sessions
- Real LLM tool calling, cited knowledge retrieval, and Twilio/Telnyx carrier dialing
- Docker Compose deployment with Postgres + pgvector and automatic migrations

## Status

| Area | State |
| --- | --- |
| Frontend routes & interactions | Complete and API-backed; no mock data or offline fallbacks |
| Auth & multi-tenancy | Invite-only, hashed sessions, workspace roles, API keys, first-owner bootstrap |
| Agents & versions | CRUD, duplicate, delete, voice validation, version snapshots and restore |
| Conversations, users, issues | API-backed list/detail/edit flows |
| Knowledge base | Ingestion, chunking, reindexing, cited retrieval (lexical or hybrid) |
| Tools | Webhook and built-in tools, schema validation, retries, call history |
| Tests & evals | Suites, deterministic checks, stored runs, batch runner, pass rates |
| Telephony | Real Twilio/Telnyx dialing, DNC enforcement, signature-verified webhooks |
| Outbound campaigns | Lifecycle, consent, calling windows, real dialing, reports, DNC |
| Channels | Real web widget, deployments, agent assignment, greetings, domains, health, stats |
| Analytics | Daily rollups, workspace/agent dashboards, outcomes, cost, latency |
| Webhooks | HMAC-signed delivery, retries, history, test events, secret rotation |
| Runtime | Text + WebSocket and optional Pipecat audio transport |
| Architect / WhatsApp | Disabled until their external services are configured |
| Backend test suite | 116 passing; ruff clean |
| Type check / production build | Passing |

## Quick start (local development)

Requirements: Node.js 20+, Python 3.12+, and [uv](https://docs.astral.sh/uv/).

### 1. Backend

```bash
cd backend
uv sync
cp .env.example .env        # then fill in the values below
uv run uvicorn app.main:app --reload --port 8000
```

Create `backend/.env` with at least:

```bash
ONEONE_ENVIRONMENT=development
ONEONE_DATABASE_URL=sqlite:///./oneone-dev.db
ONEONE_SECRET_KEY=<at-least-32-random-characters>
ONEONE_FRONTEND_URL=http://localhost:3000
ONEONE_BOOTSTRAP_EMAIL=owner@example.com
ONEONE_BOOTSTRAP_PASSWORD=<a-strong-password>
ONEONE_BOOTSTRAP_WORKSPACE_NAME=Workspace
```

The first owner is created only when the users table is empty. Public registration stays
disabled; everyone else joins through an invitation from an owner or admin.

- API: http://localhost:8000
- OpenAPI: http://localhost:8000/docs
- Health: http://localhost:8000/healthz

### 2. Frontend

```bash
npm install
npm run dev        # http://localhost:3000
```

The frontend defaults to `http://localhost:8000/api/v1`. Override it with either:

```bash
# Server-only (used by server components and route handlers)
ONEONE_API_URL=http://localhost:8000/api/v1

# Browser-facing URL baked into the client bundle
NEXT_PUBLIC_ONEONE_API_URL=http://localhost:8000/api/v1
```

Sign in at `/login` with the bootstrapped owner account. `/register` redirects to
`/login`; there is no public sign-up.

### 3. Production with Docker Compose

```bash
cp .env.example .env
# Fill in ONEONE_SECRET_KEY, ONEONE_BOOTSTRAP_EMAIL, ONEONE_BOOTSTRAP_PASSWORD,
# POSTGRES_PASSWORD, and any optional provider credentials.
docker compose up -d --build
```

Compose starts three services:

| Service | Purpose |
| --- | --- |
| `db` | `pgvector/pgvector:pg16` with a persistent `pgdata` volume |
| `backend` | FastAPI; runs `alembic upgrade head` before serving |
| `frontend` | Next.js standalone server |

The backend waits for a healthy database, applies migrations, then starts Uvicorn. The
frontend waits for a healthy backend. Health checks are exposed on both containers.
Set `ONEONE_COOKIE_SECURE=true` when serving over HTTPS; secure cookies are rejected on
plain HTTP.

The API logs one line per request with a request id, returns `X-Request-ID`, and exposes
Prometheus text metrics at `/metrics` (request counts and latency by method, route
template, and status). Set `ONEONE_METRICS_TOKEN` to require a bearer token when scraping.

## Authentication and invitations

- `ONEONE_REGISTRATION_ENABLED=false` by default. `POST /api/v1/auth/register` returns
  `403` unless it is explicitly enabled.
- The bootstrap owner is created from `ONEONE_BOOTSTRAP_EMAIL` and
  `ONEONE_BOOTSTRAP_PASSWORD` when the users table is empty.
- Owners and admins invite members by email from **Settings → Members**. Invitations use
  a single-use `oneone_inv_` token, are hashed at rest, and expire after
  `ONEONE_INVITE_TTL_HOURS` (72 by default). The API returns a copyable invite URL.
- Passwords require at least 12 characters and three of four character classes, and are
  checked against a common-password blocklist.
- Sessions are hashed tokens delivered as the HttpOnly `oneone_session` cookie. Bearer
  tokens and `oneone_sk_` API keys are also accepted.
- Roles are owner, admin, member, and viewer; viewer is read-only. Only owners can grant
  ownership, and the last owner cannot be removed.
- Login throttling is an in-process sliding window, so run a single backend replica or
  move the limiter to shared storage before scaling horizontally.

## Configuration

All settings use the `ONEONE_` prefix. See [`.env.example`](.env.example) for the full
template.

| Variable | Required | Purpose |
| --- | --- | --- |
| `ONEONE_SECRET_KEY` | Yes | Session signing and Fernet encryption of integration credentials |
| `ONEONE_DATABASE_URL` | Yes (production) | SQLAlchemy URL; SQLite for local dev, Postgres in Compose |
| `ONEONE_FRONTEND_URL` | Yes | Public frontend origin for CORS, origin checks, and invite links |
| `ONEONE_BOOTSTRAP_EMAIL` | First start | Email for the first owner |
| `ONEONE_BOOTSTRAP_PASSWORD` | First start | Password for the first owner |
| `ONEONE_BOOTSTRAP_WORKSPACE_NAME` | No | Workspace name for the first owner |
| `ONEONE_COOKIE_SECURE` | No | Force secure cookies; defaults to `true` in production |
| `ONEONE_REGISTRATION_ENABLED` | No | Public registration; `false` by default |
| `ONEONE_LLM_BASE_URL` / `_API_KEY` / `_MODEL` | Runtime | OpenAI-compatible model used by the runtime and evals |
| `ONEONE_EMBEDDING_BASE_URL` / `_API_KEY` / `_MODEL` | No | Embedding provider; retrieval is lexical when unset |
| `ONEONE_TWILIO_ACCOUNT_SID` / `_AUTH_TOKEN` | Dialing | Twilio carrier credentials |
| `ONEONE_TELNYX_API_KEY` / `_PUBLIC_KEY` | Dialing | Telnyx carrier credentials and webhook verification |
| `ONEONE_TELEPHONY_WEBHOOK_BASE_URL` | Dialing | Public base URL for carrier status callbacks |
| `ONEONE_TELEPHONY_VOICE_URL` | Dialing | Public WebSocket/TwiML voice URL |
| `ONEONE_TELEPHONY_MEDIA_TOKEN` | No | Shared token required on the Twilio media WebSocket |
| `ONEONE_ALLOWED_HOSTS` | No | Trusted Host allowlist; defaults to `*` |
| `ONEONE_CORS_ORIGINS` | No | JSON list; defaults to `ONEONE_FRONTEND_URL` |
| `ONEONE_AUTO_CREATE_TABLES` | No | `false` in production; migrations own the schema |
| `ONEONE_METRICS_TOKEN` | No | Bearer token required to scrape `/metrics`; empty allows unauthenticated scrapes |

The runtime requires a configured LLM. There is no canned-reply fallback: if the model is
unavailable the request fails with an error. Knowledge retrieval is lexical-only unless an
embedding provider is configured; Postgres uses pgvector with an HNSW cosine index for
semantic search.

## Telephony and campaigns

There is no simulated dialing. A test call or campaign dial requires:

1. A configured Twilio or Telnyx carrier.
2. An active phone number owned by the workspace.
3. An explicit E.164 destination (`to_number`).
4. Recorded consent on the campaign.
5. A destination that is not on the workspace do-not-call list.

Carrier status and inbound webhooks are verified with the provider signature. Numbers are
registered from numbers the operator already owns (E.164 or a SIP URI); the UI does not
invent "purchased" numbers.

Inbound Twilio audio uses the real Media Streams bridge at
`WS /api/v1/telephony/twilio/media`. The external TwiML gateway must create the `Call` and
`RuntimeSession` records and pass `call_id` and `session_id` as stream
`customParameters`. The bridge decodes 8 kHz µ-law, feeds the existing local audio
pipeline, and returns TTS audio as µ-law. Set `ONEONE_TELEPHONY_MEDIA_TOKEN` to require a
shared `token` custom parameter on the unauthenticated media WebSocket. Telnyx media
streaming is not implemented because it requires a Call Control `streaming_start` command
that this deployment does not issue.

Campaign audiences are imported as CSV or JSON per campaign and stored as contact rows.
The runner dials only eligible contacts: pending contacts, or previously dialed contacts
whose retry delay has elapsed and that still have attempts remaining. It re-checks the
do-not-call list before every call and refuses to dial outside the campaign calling window
or without recorded consent. Imported contacts are deduplicated by normalized phone number.

## Web channel widget

A web channel marked `live` is a real, working chat surface. The API serves:

- `GET /widget.js` - a dependency-free launcher script.
- `GET /embed/channels/{channel_id}` - the self-contained chat page.
- `GET /api/v1/public/channels/{channel_id}` - public channel config.
- `POST /api/v1/public/channels/{channel_id}/sessions` - create a runtime session.
- `POST /api/v1/public/channels/{channel_id}/sessions/{session_id}/messages` - send a turn.
- `POST /api/v1/public/channels/{channel_id}/sessions/{session_id}/end` - end the session.

Embed it with:

```html
<script src="https://api.example.com/widget.js" data-oneone-channel="web" defer></script>
```

Public traffic uses the same runtime, guardrails, procedures, workflow, tools, and
knowledge retrieval as authenticated sessions. `allowed_domains` restricts both the
public API and the iframe `frame-ancestors` policy, and a web channel cannot be
marked live until at least one domain is configured.

Only `web` and `phone` channels can be marked `live`; the other channel kinds stay in
setup until a real connector exists. The web widget requires an assigned, active
agent. Public session creation and messages are rate-limited in-process, so the
supported deployment is a single API instance until the limiter moves to Redis.

## Data lifecycle

Owners and admins can download a JSON archive, purge customer data behind a typed
confirmation phrase, and set conversation retention under **Settings → Data & privacy**.

Retention is enforced by a separate, idempotent command rather than an in-process timer,
so it works safely with any number of API replicas:

```bash
cd backend
uv run python -m app.retention
```

Schedule it (cron, systemd timer, or your platform scheduler). It deletes conversations
older than each workspace's `retention_days` and the runtime sessions and tool calls
attached to them, keeps calls and issues but unlinks them, and prints per-workspace counts.

## Voices

Voices are a read-only server catalog backed by the local Flite voices (`slt`, `kal`,
`kal16`, `awb`, `rms`, `rp`). Clients select a `voice_id`; display names are owned by the
catalog. There is no client-side voice cloning or preview generation.

## Disabled features

The following routes render an explicit "not available in this deployment" state because
their external dependencies are not part of this build:

- `/architect` and `/agents/[agentId]/architect` — requires an external agent-design service
- `/whatsapp` — requires a Meta Business account and Cloud API credentials

No mock UI is shown in their place.

## Routes

### Workspace

| Route | What it covers |
| --- | --- |
| `/` | Home dashboard: analytics, agent health, conversation volume, recent conversations, issues |
| `/agents` | Agent directory with status, metrics, and template-based creation |
| `/conversations` | Master–detail transcript viewer with filters, sentiment, latency, and cost |
| `/users` | End-user directory |
| `/issues` | Operational issues with severity, owner, and resolution state |
| `/knowledge-base` | Document library, ingestion status, chunks, retrieval settings |
| `/tools` | Tool catalog: webhooks, built-in tools, schemas, auth, test calls |
| `/voices` | Read-only voice catalog |
| `/phone-numbers` | Number inventory, assignment, inbound routing, carrier health |
| `/tests` | Test suites, scenarios, run history, pass rates |
| `/integrations` | Integration directory with encrypted credentials |
| `/channels` | Channel deployments with agent assignment, greetings, domains, health, stats |
| `/outbound` | Campaigns with lifecycle, real dialing, reports, calling windows, and DNC |
| `/settings` | Workspace, members, billing/usage, API keys, webhooks |

### Agent scope

| Route | What it covers |
| --- | --- |
| `/agents/[agentId]` | Agent spotlight: readiness, preview, metrics, recent conversations, setup |
| `.../agent` | Core config: prompt, first message, LLM, voice, language, temperature |
| `.../dashboards` | Agent analytics: volume, success, cost, CSAT, recent conversations |
| `.../procedures` | Step-by-step procedures the agent follows |
| `.../workflow` | Node-based conversation workflow |
| `.../knowledge-base` | Agent-scoped knowledge and retrieval settings |
| `.../analysis` | Outcomes, sentiment, topics, evaluations, cost, latency |
| `.../tools` | Agent-scoped tool assignments |
| `.../guardrails` | Safety, moderation, PII, and escalation rules |
| `.../tests` | Agent-scoped test suites and runs |
| `.../conversations` | Agent-scoped conversation history |
| `.../issues` | Agent-scoped issues |
| `.../users` | Agent-scoped end users |
| `.../versions` | Version history, diffs, publish, and restore |
| `.../settings` | Agent identity, details, webhooks, and deletion |

## Architecture

```
src/
  app/
    (workspace)/            Workspace routes (global sidebar + topbar)
    (agent)/agents/[agentId]/  Agent routes (agent sidebar + topbar)
    (auth)/                 Login, register redirect, invite acceptance
  components/
    ui/                     Radix-based primitives
    shell/                  Sidebars, topbars, command palette
    common/                 Page shell/header, charts, badges, avatars
    agents/ conversations/ knowledge/ tools/ tests/ telephony/ voices/
    integrations/ channels/ outbound/ settings/ guardrails/ procedures/ workflow/
  lib/
    types.ts                Domain types mirroring backend schemas
    oneone-api.ts           Strict API client; throws ApiError on failure
    oneone-auth.ts          Client auth API and member/API-key mapping
    oneone-api-server.ts    Server-only cookie forwarding and session lookup
    auth-types.ts           Auth session types
    nav.ts                  Workspace and agent navigation
    utils.ts                cn(), formatters

backend/
  app/
    main.py                 App factory, middleware, lifespan, health check
    models.py               SQLModel tables for every module
    schemas.py              Request/response contracts
    services.py             Slug/id generation and defaults
    auth.py                 Bootstrap, invitations, sessions, API keys, roles
    security.py             Password policy, rate limiting, Fernet encryption
    embeddings.py           Optional embedding provider (no hashed fallback)
    knowledge.py            Chunking and cited retrieval
    tools.py                Schema validation, webhook execution, retries, built-ins
    runtime.py              Session lifecycle, LLM tool calling, streaming
    evals.py                Scenario replay, checks, run persistence, pass rates
    analytics.py            Daily rollups, window metrics, outcomes, cost, latency
    webhooks.py             Event catalog, HMAC signing, delivery, retries
    carrier.py              Twilio/Telnyx client and webhook verification
    telephony.py            Numbers, calls, carrier dialing, DNC enforcement
    audio.py / audio_pipeline.py  Optional Whisper/Flite/Pipecat transport
    seed.py                 Test fixtures only; never called at runtime
    core/                   Settings, tenant-scoped engine, bootstrap
    api/routes/             One router per module
  migrations/               Alembic environment and production schema
  tests/                    In-memory SQLite API tests

Dockerfile                  Next.js standalone image
backend/Dockerfile          FastAPI image with migration entrypoint
docker-compose.yml          Postgres/pgvector + backend + frontend
```

Implementation notes:

- **Next.js 16 App Router**, React 19, TypeScript, Tailwind CSS 4.
- Radix UI primitives are wrapped in `components/ui` so styling stays consistent.
- `TenantSession` automatically filters and assigns every table with a `workspace_id`.
- The API client throws on HTTP or network failure; views surface errors instead of
  falling back to local fixtures. Only `getAgentFromApi` maps a `404` to `null`.
- Layouts are responsive from 390 px up; wide tables scroll inside their cards.
- `⌘K` / `Ctrl+K` opens the command palette for navigation and quick actions.

## Verification

```bash
npm run typecheck
npm run build

cd backend
uv run ruff check app tests
uv run pytest
```

Tests use an in-memory SQLite database seeded with fixtures and never touch development
data. To exercise PostgreSQL:

```bash
cd backend
$env:ONEONE_DATABASE_URL="postgresql+psycopg://oneone:oneone@127.0.0.1:5433/oneone"
uv run alembic upgrade head
```

## Security

- Strict CORS and origin checks on unsafe methods.
- Trusted Host allowlist and request IDs.
- 10 MB request body limit and security headers (including HSTS in production).
- HttpOnly, SameSite cookies; secure by default in production.
- Login throttling and password policy.
- Integration credentials encrypted at rest with a key derived from `ONEONE_SECRET_KEY`.
- Webhook signatures verified for Twilio and Telnyx callbacks.
- Tenant isolation enforced at the session layer.

Rotating `ONEONE_SECRET_KEY` invalidates existing sessions and makes previously encrypted
integration credentials unreadable, so plan rotation accordingly.
