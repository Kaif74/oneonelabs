# OneOne Labs

An open-source, ElevenLabs Agents–style workspace for building, testing, and deploying
voice and chat agents. The frontend is complete with rich mock data, and agents,
conversations, knowledge, tools, telephony, tests, channels, outbound campaigns,
analytics, and webhooks read from the FastAPI backend when it is running.

- Warm, light, dense operator UI
- Separate workspace and agent scopes
- Command palette (`⌘K` / `Ctrl+K`), live call preview, toast feedback
- Every route builds and renders; no external services required

## Status

| Area | State |
| --- | --- |
| Frontend routes & interactions | Complete (agents, conversations, knowledge, tools, telephony, tests, channels, outbound, analytics, webhooks, preview API-backed; other views mock/local) |
| Backend core + agents + conversations + knowledge + tools | Complete (SQLite, seeded, tested) |
| Telephony | Complete (numbers, assignment, calls, carriers, stats, demo test calls) |
| Tests & evals | Complete (suites, runs, checks, transcripts, batch runner) |
| Channels | Complete (deployments, agent assignment, health, stats, snippets) |
| Outbound campaigns | Complete (lifecycle, calling windows, simulated dialing, reports, DNC) |
| Analytics | Complete (daily rollups, workspace/agent dashboards, outcomes, sentiment, topics, evaluations, cost, latency) |
| Webhooks | Complete (signed delivery, retries, history, test events, secret rotation) |
| Text runtime control plane + BYOK provider | Complete (REST + WebSocket) |
| Pipecat audio transport | Complete (local Whisper STT + Flite TTS, WebSocket PCM16) |
| Backend test suite | 73 passing; ruff clean |
| Type check / production build | Passing |
| Mobile + desktop visual QA | Passing (390 px and 1440 px, no overflow, no console errors) |
| Auth + multi-tenancy | Complete (hashed sessions, workspace roles, API keys, viewer read-only) |
| PostgreSQL + pgvector + migrations | Complete (Alembic initial schema, HNSW index, hybrid retrieval) |

## Quick start

Requires Node.js 20+.

```bash
npm install
npm run dev        # http://localhost:3000
npm run build      # production build
npm run typecheck  # tsc --noEmit
```

Most views run on mock data with no environment variables. The agents, conversations,
knowledge, tools, telephony, tests, channels, outbound, analytics, webhooks, and live
preview views use the local API when it is running:

```bash
# Optional; defaults to http://localhost:8000/api/v1
NEXT_PUBLIC_ONEONE_API_URL=http://localhost:8000/api/v1 npm run dev
```

### Accounts and auth

The API seeds two workspaces and three demo users. Sign in at `/login`:

| Account | Email | Password | Access |
| --- | --- | --- | --- |
| Demo owner | `inni@oneonelabs.dev` | `oneone-demo` | Owner of Inni's workspace, admin of Acme Support |
| Demo viewer | `viewer@oneonelabs.dev` | `oneone-demo` | Read-only member of Inni's workspace |
| Acme owner | `maya@acme.com` | `oneone-demo` | Owner of the empty Acme Support workspace |

Sessions are HttpOnly cookies backed by hashed tokens. `ONEONE_AUTH_REQUIRED=false`
keeps the anonymous demo fallback available; set it to `true` to require a session.
Every data route is scoped to the active workspace, and `POST /auth/workspaces` lets
any signed-in user create another workspace.

With the API up, the list pages render server-fetched data, **Preview → Start conversation**
creates a real runtime session, streams assistant deltas over WebSocket, and shows knowledge
citations and tool calls. Choose **Voice** in the preview to speak instead: the browser
streams 16 kHz PCM16 to the Pipecat pipeline, a local Whisper model transcribes it, and a
local Flite voice speaks the grounded reply. If the API is unreachable, those views fall
back to the scripted mock data.

Voice needs ffmpeg with the `whisper` and `flite` filters, plus the Whisper model:

```bash
cd backend
uv sync --extra audio
mkdir -p models
curl -L -o models/ggml-tiny.en.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-tiny.en.bin
```

`GET /api/v1/runtime/status` reports whether audio is ready. Without the audio extra the
text preview keeps working and the voice route returns a clear setup error.

### Backend

Requires [uv](https://docs.astral.sh/uv/).

```bash
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
uv run pytest
```

The API seeds two workspaces, three users, and their memberships, four agents, seven
conversations, five knowledge documents, seven tools, four phone numbers, eight calls,
eight tests, six test-run records, five channel deployments, four outbound campaigns,
four do-not-call entries, seven days of analytics rollups, and two webhook endpoints
with delivery history into SQLite on first start. See [`backend/README.md`](backend/README.md) for endpoints and
configuration.

## Routes

### Workspace

| Route | What it covers |
| --- | --- |
| `/` | Home dashboard: live analytics, agent health, conversation volume, performance, recent conversations, issues |
| `/agents` | Agent directory with status, channels, metrics, and creation flow |
| `/architect` | Describe-an-agent flow that drafts a full agent proposal and hands off to the builder |
| `/conversations` | Master–detail transcript viewer with filters, sentiment, latency, cost, and an audio player mock |
| `/users` | End-user directory aggregated across conversations |
| `/issues` | Operational issues with severity, owner, and resolution state |
| `/knowledge-base` | Document library, ingestion status, chunk/retrieval settings |
| `/tools` | Tool catalog: webhooks, built-in tools, schemas, auth, test calls |
| `/voices` | Voice library, provider badges, previews, and BYOK provider cards |
| `/phone-numbers` | Number inventory, assignment, inbound routing, SIP/telephony health |
| `/tests` | Test suites, scenarios, run history, pass rates |
| `/integrations` | Integration directory with connected/available split, scopes, credential vault |
| `/channels` | API-backed channel deployments with agent assignment, greetings, domains, health, traffic, and deploy snippets |
| `/whatsapp` | Meta setup checklist, sandbox chat preview, templates, messaging policy |
| `/outbound` | API-backed campaigns with progress, pause/resume/launch, dialing, reports, calling windows, DNC management, and new-campaign wizard |
| `/settings` | General, members, billing & usage, API keys, API-backed webhooks, data & compliance, limits & alerts |

### Agent scope

Every agent has its own sidebar and workspace:

| Route | What it covers |
| --- | --- |
| `/agents/[agentId]` | Agent Spotlight: readiness, live preview, metrics, recent conversations, setup checklist |
| `.../agent` | Core configuration: prompt, first message, LLM, voice, language, temperature, tools, knowledge |
| `.../architect` | Per-agent Architect for iterating on the design |
| `.../dashboards` | Agent analytics from API rollups: volume, success, cost, CSAT, recent conversations |
| `.../procedures` | Step-by-step procedures the agent follows |
| `.../workflow` | Node-based conversation/workflow canvas |
| `.../knowledge-base` | Agent-scoped knowledge and retrieval settings |
| `.../analysis` | API-backed transcript analysis: outcomes, sentiment, topics, evaluations, cost, latency |
| `.../tools` | Agent-scoped tool assignments |
| `.../guardrails` | Safety, moderation, PII, and escalation rules |
| `.../tests` | Agent-scoped test suites and runs |
| `.../conversations` | Agent-scoped conversation history |
| `.../issues` | Agent-scoped issues |
| `.../users` | Agent-scoped end users |
| `.../versions` | Version history, diffs, publish/rollback |
| `.../settings` | Agent metadata, channels, destructive actions |

## Feature parity with ElevenLabs Agents

| Capability | Prototype |
| --- | --- |
| Agent builder (prompt, first message, LLM, voice, language, temperature) | Yes |
| Agent templates / creation flow | Yes; new agents persist through the API |
| Agent Spotlight with setup readiness | Yes |
| Live preview drawer with transcript | Live text or voice runtime with citations and tool calls; mock fallback |
| Knowledge base (docs, chunks, retrieval config) | Yes; reads API, ingestion dialog still local |
| Tools (webhook + built-in, schema, auth, test) | Yes; reads API, test runs still local |
| Tests (suites, scenarios, runs, pass rate) | Yes; API-backed suites, checks, transcripts, and batch runs |
| Procedures / workflow canvas | Yes |
| Guardrails and analysis | Yes |
| Version control with diffs and rollback | Yes |
| Conversations (transcripts, sentiment, latency, cost, audio player) | Yes |
| Workspace + agent analytics dashboards | Yes; API-backed rollups, deltas, outcomes, sentiment, topics, evaluations, cost, and latency |
| Users and issues | Yes |
| Phone numbers and SIP/Twilio routing | Yes; API-backed numbers, assignment, calls, carriers, demo test calls |
| WhatsApp Business (templates, opt-in, 24-hour window) | Yes, mock |
| Outbound campaigns (calling windows, retries, DNC) | Yes; API-backed campaigns, status lifecycle, simulated dialing, reports, and DNC management |
| Channels (web widget, phone, SMS, Slack, email, Telegram, Teams) | Yes; API-backed deployments, assignment, health, and stats |
| Integrations directory + credential vault | Yes, mock |
| Workspace settings (members, billing, API keys, webhooks, compliance, limits) | Yes; webhook endpoints, deliveries, and signing secret are API-backed |
| Webhooks | Yes; HMAC-SHA256 signatures, per-endpoint retries, delivery history, test events, pause/resume, secret rotation |
| Architect (describe → proposal → build) | Yes |

Voice providers shown in the UI: **Kokoro 82M, Piper, XTTS v2, Chatterbox** as open-source
defaults, with optional **ElevenLabs, OpenAI, Cartesia** BYOK entries. The live preview
currently uses the local Flite voice; the provider cards remain previews while the backend
adapters are built.

## Architecture

```
src/
  app/
    (workspace)/        Workspace-scoped routes (global sidebar + topbar)
    (agent)/agents/[agentId]/  Agent-scoped routes (agent sidebar + topbar)
    layout.tsx          Fonts, toaster, command menu, tooltip provider
    globals.css         Design tokens, base styles, animations
  components/
    ui/                 Radix-based primitives (button, dialog, select, tabs, …)
    shell/              Sidebars, topbars, command palette
    common/             Page shell/header, charts, badges, avatars
    agents/             Config, preview, create dialog, quick actions
    conversations/      Master–detail transcript UI
    knowledge/ tools/ tests/ telephony/ voices/ …
    integrations/ channels/ outbound/ settings/ architect/
  lib/
    types.ts            Domain types
    mock-data.ts        All demo data (single source of truth)
    oneone-api.ts       API client, mappers, and mock fallbacks
    oneone-auth.ts      Client auth API and member/API-key mapping
    oneone-api-server.ts Server-only cookie forwarding and session lookup
    auth-types.ts       Auth session types and demo fallback
    nav.ts              Workspace and agent navigation
    utils.ts            cn(), formatters

backend/
  app/
    main.py             FastAPI app factory, CORS, lifespan
    models.py           SQLModel tables (Agent, Conversation, KnowledgeDocument, KnowledgeChunk, Tool, ToolCall, RuntimeSession, PhoneNumber, Call, AgentTest, TestRun, ChannelDeployment, OutboundCampaign, DoNotCallEntry, AnalyticsDaily, WebhookEndpoint, WebhookDelivery, AppSetting, User, Workspace, WorkspaceMember, AuthSession, ApiKey)
    schemas.py          Request/response contracts
    services.py         Slug/id generation, defaults
    auth.py             Password hashing, sessions, API keys, roles, seeding
    embeddings.py       Local hashed embeddings + optional remote provider
    knowledge.py        Chunking, hybrid lexical + semantic retrieval
    tools.py            Schema validation, webhook execution, retries, built-ins
    runtime.py          Session lifecycle, grounded replies, citations, streaming
    evals.py            Scenario replay, checks, run persistence, pass rates
    analytics.py        Daily rollups, window metrics, outcomes, cost, latency
    webhooks.py         Event catalog, HMAC signing, delivery, retries, emission
    audio.py            ffmpeg Whisper STT and Flite TTS helpers
    audio_pipeline.py   Pipecat VAD/STT/reply/TTS processors and lifecycle
    seed.py             Demo data mirroring the frontend
    core/               Settings, engine, tenant-scoped session, table creation
    api/routes/         auth.py, agents.py, conversations.py, knowledge.py, runtime.py, telephony.py, tests.py, channels.py, campaigns.py, analytics.py, webhooks.py, tools.py, meta.py
  migrations/          Alembic environment and initial schema
  tests/                In-memory SQLite API tests
```

Design and implementation notes:

- **Next.js 16 App Router**, React 19, TypeScript, Tailwind CSS 4.
- Radix UI primitives are wrapped in `components/ui` so styling stays consistent.
- Agent creation persists through the API; analytics and webhook settings are API-backed,
  and remaining mutations are local React state plus Sonner toasts. List views fall back
  to mock data when the API is offline.
- Layouts are responsive from 390 px up; wide tables scroll inside their cards rather
  than forcing page-level overflow.
- `⌘K` / `Ctrl+K` opens the command palette for navigation and quick actions.

## Backend roadmap

**Done:** core API (FastAPI, SQLModel, settings, CORS, seeding), agents CRUD with
duplicate, conversation ingestion/list/detail/update, knowledge ingestion with
chunking plus cited lexical retrieval, tools with schema validation, retries,
webhook execution, auth, and call logs, a text runtime with session lifecycle,
conversation mirroring, WebSocket streaming, built-in tool intents, and an optional
OpenAI-compatible provider with local fallback, plus a Pipecat audio transport with
energy VAD, local Whisper STT, Flite TTS, and PCM16 WebSocket framing. Telephony covers
number inventory, agent assignment, carrier modes, call logging, stats, and simulated
test calls; real Twilio/Telnyx dialing is the remaining carrier step. Tests & evals
cover suites, scenario/tool/guardrail checks, stored checks and transcripts, a batch
runner, and cumulative pass rates. Channels covers deployments across web, phone,
WhatsApp, SMS, Slack, email, Telegram, and Teams with agent assignment, greetings,
allowed domains, health, and 24-hour traffic stats. Outbound campaigns cover lifecycle
status, calling windows, retries, audience progress, simulated dialing into the telephony
call log, campaign reports, and do-not-call management. Analytics adds daily rollups,
workspace and per-agent dashboards, previous-window deltas, outcome scaling, sentiment,
topics, evaluations, cost breakdowns, and latency; webhooks add workspace-level HMAC-SHA256
signing, endpoint CRUD, per-endpoint retries, delivery history, test events, health, and
event emission for conversation, tool, channel, and campaign changes.

Authentication and tenancy add users, workspaces, memberships, hashed sessions, API keys,
and owner/admin/member/viewer roles; tenant-scoped sessions filter and assign every table
with a `workspace_id`. PostgreSQL support adds Alembic migrations, a pgvector
`vector(768)` column, an HNSW cosine index, and hybrid lexical + semantic retrieval.

Next modules, each replacing a slice of mock data:

1. **LLM-as-judge evals** — scored transcripts and regression gates beyond deterministic
   criteria and keyword checks.
2. **Real telephony** — Twilio/Telnyx provisioning and dialing behind the existing
   telephony contracts.
3. **BYOK voice providers** — optional hosted STT/TTS adapters alongside the local stack.

Default voice stack stays fully open source (Kokoro/Piper/XTTS/Chatterbox); BYOK providers
are optional adapters behind the same TTS interface. SQLite remains the zero-config
development default; set `ONEONE_DATABASE_URL` to a Postgres URL to use pgvector semantic
retrieval in production.

## Verification

```bash
npx tsc --noEmit
npm run build

cd backend
uv run ruff check .
uv run pytest
```

All pass as of the current commit. Visual checks were run with headless Chrome/Puppeteer
at 1440×1000 and 390×844 across the main routes; no horizontal overflow or console errors
remain. The wired preview was verified on desktop: greeting, streamed reply, citations,
end-call, and automatic session cleanup on disconnect. Agent creation was smoke-tested
through the API and the new agent's config page rendered from the API. The voice preview
was verified in Chrome with a scripted microphone: mic capture, audio readiness, Whisper
transcript, grounded reply, and playback all completed without console errors. The audio
WebSocket was also exercised end-to-end with synthesized PCM16 speech. The telephony
module was verified against the running API (4 numbers, 8 calls, 620 inbound, 62.5%
connect rate) and the phone numbers page was checked at 1440 px and 390 px with the
assigned-agent selects, carrier cards, and recent-call table rendering from live data.
The tests module was verified against the API with 8 suites, 6 stored runs, a 95.8%
cumulative pass rate, and 1106.7 ms average latency; a live run reproduced the 66.7%
out-of-hours failure, the batch runner selected the failing and unrun hotel tests, and
the test detail dialog rendered stored checks and transcripts on desktop and mobile.
The channels module was verified against the API with 5 deployments (3 live, 1 setup,
1 paused), 1,284 conversations in 24 hours, and a 1056.7 ms traffic-weighted first
response; creating an Email channel, saving a greeting, and the health refresh all
completed through the UI, and the page rendered without overflow at 1440 px and 390 px.
The outbound module was verified against the API with 4 campaigns (1 running, 1 scheduled,
1 draft, 1 completed), 1,006 contacts, 578 reached, a 61.0% connect rate, and 42 meetings;
campaign creation, launch/pause/resume transitions, duplication, reports, and DNC add/remove
all completed through the UI. The page rendered without horizontal overflow at 1440 px and
390 px, with mobile tabs wrapping into a compact grid. The analytics dashboards were verified
against the API at 1440 px and 390 px with 569 conversations, 78.6% success, $81.05 total
cost, 8 calls at a 62.5% connect rate, outcome segments summing to the headline count, and
the agent dashboard showing 5 recent conversations; no console errors were recorded. Webhook
settings were verified with 2 endpoints and 32 deliveries at 90.6% success: secret rotation,
adding a local endpoint, sending a signed `webhook.test` (HTTP 200 with an HMAC-SHA256
signature at the receiver), viewing delivery history, and removing the endpoint all completed
through the UI while the seeded endpoints stayed intact. Auth and tenancy were verified
end-to-end against a fresh SQLite seed: owner login, workspace switch to Acme Support
(0 agents), workspace creation, sign-out, member invite/role change/removal, and API-key
creation with a one-time secret plus revocation; the members page rendered at 390 px with
no page overflow and no console errors. The same auth routes and seed were exercised
against PostgreSQL/pgvector: migration applied, 24 tables created, the HNSW cosine index
present, 768-dimension chunk embeddings stored, and cited semantic search returned the
cancellation policy document.
