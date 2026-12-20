# OneOne Labs

OneOne Labs is a self-hosted voice agent platform for agencies and technical teams.
Build inbound support agents and outbound reminder campaigns using your own cloud,
AI, speech and carrier accounts. The operator workspace brings together agent design,
testing, call history and private recordings.

**Status:** Development and pilot baseline. The core application runs from source with
Docker Compose. Signed customer images, an AWS installer and live carrier and speech
qualification are still ahead.

## What you can build

| Capability | What's implemented |
| --- | --- |
| Agent design and testing | Drafts, immutable published releases, procedures, conditional workflows, tools, guardrails, transcripts and scripted text evaluations. Live sessions pin the published release. |
| Developer API | Scoped, expiring keys for agent configuration, scripted tests, publication, and webhook subscriptions, with an in-product reference generated from the installed API. |
| Bring your own keys | Workspace-managed LLM and Deepgram connections with encrypted credentials, connection checks and rotation. The LLM adapter uses a compatible chat-completion API. Browser preview supports text and streamed microphone audio with Nova-3 and Flux. |
| Knowledge | Background ingestion for text, files and URLs. Published agents can pin a versioned knowledge index. Retrieval supports lexical search, local multilingual e5 embeddings on CPU, or an embedding endpoint. |
| Phone agents | Twilio inbound and outbound media with interruption, DTMF, silence handling and human transfer with a spoken fallback. Twilio and browser audio use the same voice worker pool. |
| Campaigns | Durable dispatch and attempt history with consent, do-not-call, destination, calling-window, capacity and license checks. Uncertain carrier outcomes require reconciliation before retrying. |
| Recordings | Per-call disclosure and consent policies, private filesystem or S3 storage, authenticated playback and export, and durable deletion and retention. |
| Pilot access and operations | Installation-bound 7-day and 30-day passes, diagnostics, redacted support bundles, and encrypted backup and restore for PostgreSQL and private filesystem storage. |

New AI sessions and outbound calls require a valid pass in a standard Compose deployment.
At expiry, admitted calls can finish within their existing session deadline. Login, renewal
and data access stay available. Campaigns require an explicit resume after renewal.
Customers pay their cloud, AI and carrier providers directly. See the [licensing
guide](docs/LICENSING.md) and [usage cost notes](docs/USAGE_COSTS.md).

## Run locally

Use Node.js 22, Python 3.12 and uv for the source development setup used in CI.
From the repository root, start the backend in PowerShell:

```powershell
cd backend
uv sync --frozen --extra audio
$env:ONEONE_ENVIRONMENT = 'development'
$env:ONEONE_DATABASE_URL = 'sqlite:///./oneone-dev.db'
$env:ONEONE_AUTO_CREATE_TABLES = 'true'
$env:ONEONE_SECRET_KEY = '<replace-with-a-stable-random-secret-of-at-least-32-characters>'
$env:ONEONE_FRONTEND_URL = 'http://localhost:3000'
$env:ONEONE_LICENSE_DEV_MODE = 'true'
uv run uvicorn app.main:app --reload --port 8000
```

From the repository root in a second terminal:

```powershell
npm ci
npm run dev
```

Open [localhost:3000/register](http://localhost:3000/register) to create an account
and workspace. In **Settings → AI connections**, add an LLM connection with its HTTPS
API base, model ID and key. Add a Deepgram connection for voice, then assign the
connections to an agent and open **Preview**. Custom LLM hosts must be included in the
backend's `ONEONE_PROVIDER_ALLOWED_HOSTS`. Keep populated environment files out of Git.
A connection check verifies account access. Preview exercises the chosen models and
uses the connected provider accounts.

Select **Docs** in the application to open the OneOne Labs guides and API reference.
Create an API key from **Settings → Developers → API keys** and follow the
[developer quickstart](docs/DEVELOPER_API.md). The installed schema is served at
`/api/v1/openapi.json` and coding-agent instructions are at `/llms.txt`.

If a previously auto-created local SQLite file needs a schema update, stop
the local backend. Preview the supported additive changes, then create a
separate upgraded database with a new filename:

```powershell
cd backend
uv run python -m app.sqlite_local_upgrade --source oneone-dev.db --preview
uv run python -m app.sqlite_local_upgrade --source oneone-dev.db --output oneone-dev-updated.db
$env:ONEONE_DATABASE_URL = 'sqlite:///./oneone-dev-updated.db'
```

Validate the copy and keep the original available for rollback. The command
neither replaces the source nor stamps a migration history; it refuses
unrecognized schemas and databases with an Alembic history. For a database
managed by Alembic, use the normal backup and migration process.

Use Compose for the full stack with PostgreSQL/pgvector, Redis, Caddy and dedicated
workers for voice, knowledge, campaigns and recordings.

```powershell
Copy-Item .env.example .env
# Replace both database passwords, ONEONE_SECRET_KEY and ONEONE_VOICE_WORKER_SECRET.
docker compose up -d --build
docker compose ps
```

The default entry point is [localhost:3000](http://localhost:3000). Caddy routes browser
HTTP and WebSocket traffic through same-origin `/api/v1`. The API, database and Redis
stay on the private Compose network. The API uses a restricted database role and a
separate service applies migrations.

For a pilot deployment, configure the public HTTPS origin, designate the installation
administrator and activate a pilot pass before running agent sessions or calls. See the
[operator guide](docs/operations.md), [licensing guide](docs/LICENSING.md) and
[recording setup](docs/CALL_RECORDINGS.md). Back up existing data before applying
migrations or changing the application encryption key. See the [backup and restore
runbook](docs/BACKUP_RESTORE.md).

## Verification and release status

```powershell
cd backend
uv sync --frozen --extra audio
uv run ruff check app tests ../scripts
uv run pytest -p no:cacheprovider
cd ..
npm ci
npm run typecheck
npm run build
```

The merged recordings PR passed CI, including PostgreSQL migrations, restricted-role
PostgreSQL, real Redis and Celery worker tests, and encrypted backup/restore acceptance.
The carrier adapters in those recording tests are simulated. See the
[verification guide](docs/VERIFICATION.md) and [recorded results](docs/VERIFICATION_RESULTS.md).

Release work includes protected first-owner setup, the browser setup wizard, signed
images, AWS CloudFormation, automated off-host backups and upgrade/restore acceptance.
Live Twilio and S3 checks, Exotel for domestic India calling, English/Hindi speech
qualification and the two-hour soak at the proposed ten-call limit remain open.
Pilot passes use administrative issuance today. Checkout, verified payments and receipts
are planned. See the [implementation plan](docs/IMPLEMENTATION_STATUS.md) and
[redistribution inventory](docs/legal/README.md).
