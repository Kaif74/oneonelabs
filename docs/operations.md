# Production operations

This document covers the operational contract for the Docker Compose deployment:
health checks, configuration, migrations, backups, logs, secret rotation, rate
limiting, and scaling limits. It describes the current implementation; it does not
promise capabilities that are not present in the repository.

## Deployment shape

`docker-compose.yml` defines three services:

| Service | Image / build | Role |
| --- | --- | --- |
| `db` | `pgvector/pgvector:pg16` | PostgreSQL 16 with the `vector` extension and a persistent `pgdata` volume |
| `backend` | `backend/Dockerfile` | FastAPI + Alembic; runs migrations in `entrypoint.sh` before starting Uvicorn |
| `frontend` | root `Dockerfile` | Next.js standalone server |

The supported production shape is **one backend replica**. See
[Rate limiting and scaling](#rate-limiting-and-scaling) before adding replicas.

## Health checks

### API health endpoint

`GET /healthz` is the application health endpoint. It is not under `/api/v1` and
does not require authentication.

- **Healthy**: `200` with
  `{"status":"ok","database":"ok","environment":"production"}`.
- **Unhealthy**: `503` with
  `{"status":"unhealthy","database":"unavailable"}` when the `SELECT 1` database
  probe fails.

The endpoint intentionally checks database connectivity only. It does **not**
verify the current Alembic revision, LLM/embedding provider availability, carrier
credentials, disk space, or background jobs. A `200` means the API process can
reach its database, not that every integration is configured.

```bash
curl -fsS http://localhost:8000/healthz
docker compose ps
docker compose logs --tail=200 backend
```

### Prometheus metrics endpoint

`GET /metrics` exposes a small dependency-free Prometheus text exposition with
in-process request counters, latency summaries, build info, and process start
time. It is **not** a health check and should not be used as one.

- If `ONEONE_METRICS_TOKEN` is empty (the default), `/metrics` is unauthenticated.
  Restrict it at the network layer or set the token.
- If the token is set, requests must send
  `Authorization: Bearer <token>`; otherwise the endpoint returns `401`.
- Metrics are per process. With multiple replicas, scrape every replica or use a
  service-discovery setup.

```bash
# Unauthenticated (only on a trusted network):
curl -fsS http://localhost:8000/metrics | head

# Token-protected:
curl -fsS -H "Authorization: Bearer $ONEONE_METRICS_TOKEN" \
  http://localhost:8000/metrics
```

There is no Prometheus server, dashboard, alert rule, or long-term metrics store
in this repository.

### Container health checks

- `db`: `pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"` every 10 seconds.
- `backend`: HTTP request to `http://127.0.0.1:8000/healthz` every 15 seconds,
  with a 30-second start period so migrations can finish.
- `frontend`: HTTP request to `http://127.0.0.1:3000/login` every 15 seconds
  (defined in the root `Dockerfile`).

Compose starts the backend only after the database is healthy, and the frontend
only after the backend is healthy. A failing health check makes the container
`unhealthy`; it does not automatically roll back a deployment.

## Required environment variables

Copy `.env.example` to `.env` and fill it in. Never commit the populated `.env`.

### Required for Compose

| Variable | Why |
| --- | --- |
| `ONEONE_SECRET_KEY` | Required by Compose interpolation. Derives the Fernet key used to encrypt stored integration credentials. Use at least 32 random characters. |
| `POSTGRES_PASSWORD` | Database password. Use a long random value; do not keep the example default. |
| `ONEONE_FRONTEND_URL` | Public frontend origin used for CORS, origin checks, and invite links. |
| `NEXT_PUBLIC_ONEONE_API_URL` | Browser-facing API URL, baked into the frontend bundle at build time. Changing it requires rebuilding the frontend image. |
| `ONEONE_BOOTSTRAP_EMAIL` / `ONEONE_BOOTSTRAP_PASSWORD` | Optional: creates the first owner only when the `users` table is empty. Public signup at `/register` also creates an owner and workspace. Changing bootstrap values later does not change an existing password. |

### Set by Compose for the backend

Compose sets these production defaults. Preserve them unless you have a specific
reason to change them:

| Variable | Compose default | Notes |
| --- | --- | --- |
| `ONEONE_ENVIRONMENT` | `production` | Enables production behavior such as HSTS. |
| `ONEONE_DATABASE_URL` | `postgresql+psycopg://...@db:5432/...` | Internal Compose network address. |
| `ONEONE_AUTO_CREATE_TABLES` | `false` | Migrations own the schema. Do not enable this in production. |
| `ONEONE_COOKIE_SECURE` | `false` (from `.env.example`) | Set to `true` when the frontend is served over HTTPS. Secure cookies are rejected on plain HTTP. |
| `ONEONE_COOKIE_DOMAIN` | empty (pass-through) | Set when the frontend and API share a parent domain; empty keeps the cookie host-only. |
| `ONEONE_SESSION_TTL_DAYS` | `14` | Session lifetime in days. |
| `ONEONE_INVITE_TTL_HOURS` | `72` | Invitation lifetime in hours. |
| `ONEONE_PASSWORD_RESET_TTL_MINUTES` | `60` | Password-reset token lifetime in minutes. |
| `ONEONE_LOGIN_MAX_ATTEMPTS` / `ONEONE_LOGIN_WINDOW_SECONDS` | `8` / `300` | In-process login throttle. See [Rate limiting and scaling](#rate-limiting-and-scaling). |
| `ONEONE_ALLOWED_HOSTS` | `["localhost","127.0.0.1","backend"]` | Add your public API hostname before exposing the API through a proxy or load balancer. |
| `ONEONE_CORS_ORIGINS` | `["<ONEONE_FRONTEND_URL>"]` | Keep it to the real frontend origin. |
| `ONEONE_LOG_LEVEL` | `INFO` | Use `DEBUG` only temporarily; debug logs can include sensitive operational detail. |
| `ONEONE_METRICS_TOKEN` | empty (pass-through) | Optional bearer token for `/metrics`. Set it whenever the backend port is reachable beyond a trusted scrape network. |

### Runtime integrations (optional unless used)

These are passed through by Compose and are empty by default:

- **LLM** (`ONEONE_LLM_BASE_URL`, `ONEONE_LLM_API_KEY`, `ONEONE_LLM_MODEL`):
  required for live runtime conversations. There is no canned-reply fallback.
- **Embeddings** (`ONEONE_EMBEDDING_*`): optional; retrieval is lexical when
  unset. Postgres uses pgvector and an HNSW cosine index for semantic search.
- **Telephony** (`ONEONE_TWILIO_*`, `ONEONE_TELNYX_*`,
  `ONEONE_TELEPHONY_WEBHOOK_BASE_URL`, `ONEONE_TELEPHONY_VOICE_URL`): required
  only for real dialing and carrier webhooks. `ONEONE_TELEPHONY_MEDIA_TOKEN` is
  optional and adds a shared `token` custom parameter requirement to the
  unauthenticated Twilio media WebSocket at `WS /api/v1/telephony/twilio/media`.
  Telnyx media streaming is not implemented; Telnyx is used for dialing and
  status events only.
- **SMTP** (`ONEONE_SMTP_*`): required for password-reset email. Invitations can
  still be copied from the UI without SMTP. Reset tokens use the `oneone_rst_`
  prefix, are stored hashed, are single-use, and expire after
  `ONEONE_PASSWORD_RESET_TTL_MINUTES` (60 by default). Without SMTP,
  `POST /api/v1/auth/password/forgot` returns `503`.
- **Outbound fetch policy** (`ONEONE_ALLOW_PRIVATE_WEBHOOKS`): keep `false` in
  production. It is the SSRF boundary for tool calls, webhook delivery,
  integration health checks, and knowledge URL ingestion; setting it to `true`
  permits private and loopback destinations.

See `.env.example` for the full template and `backend/app/core/config.py` for the
authoritative setting names and defaults.

## Migrations and startup

The backend entrypoint is:

```sh
alembic upgrade head
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 ...
```

A migration failure stops the container before Uvicorn starts. Because the service
uses `restart: unless-stopped`, Compose will keep restarting the backend until the
migration problem is fixed. Inspect `docker compose logs backend` when the backend
never becomes healthy.

At application startup, `init_db()`:

1. Ensures the Postgres `vector` extension exists.
2. Creates tables only if `ONEONE_AUTO_CREATE_TABLES=true`. In production this is
   `false`, so Alembic is the only schema owner.
3. Creates the first owner when the `users` table is empty and bootstrap
   credentials are configured.

Operational rules:

- Do not edit an already-applied migration. Add a new revision.
- Take a backup before applying migrations to a database with real data.
- Run migrations as part of the deployment, not by hand against production unless
  you are recovering from a failed deployment.
- Check the current revision with:

```bash
docker compose exec backend alembic current
docker compose exec backend alembic history --verbose
```

Manual migration from a development checkout:

```bash
cd backend
ONEONE_DATABASE_URL='postgresql+psycopg://oneone:...@127.0.0.1:5432/oneone' \
  uv run alembic upgrade head
```

**Multiple replicas:** every backend container runs `alembic upgrade head` on
start. Concurrent migration attempts can race. The current supported deployment is
one backend replica. If you scale the backend, move migrations to a single
one-off deployment job (or add an advisory lock) and remove the migration command
from the per-replica entrypoint.

## Backup and restore

The repository provides logical backup scripts:

- `scripts/backup.sh` — `pg_dump` custom-format backup.
- `scripts/restore.sh` — `pg_restore` restore with an explicit confirmation.

Both scripts require `ONEONE_DATABASE_URL` and a PostgreSQL URL. SQLAlchemy
`postgresql+psycopg://` URLs are normalized to `postgresql://` for the PostgreSQL
client tools. SQLite URLs are rejected.

### Backup

```bash
# From a host that can reach the database and has pg_dump/pg_restore installed:
ONEONE_DATABASE_URL='postgresql+psycopg://oneone:password@db.example.com:5432/oneone' \
  scripts/backup.sh ./backups
```

The output is `backups/oneone-<UTC timestamp>.dump` in PostgreSQL custom format,
compressed, with ownership and privileges omitted. The script refuses to overwrite
an existing file and verifies that the archive is readable before moving it into
place.

The scripts pass the URL to libpq. If the URL contains a password, it may be
visible in the process list on a shared host; prefer a `.pgpass` file or
`PGPASSWORD` with a passwordless URL where your platform supports it.

The Compose database port is **not published to the host** by default. To back up
a Compose deployment, run the script from a container attached to the Compose
network, for example:

```bash
docker run --rm --network oneone_default \
  -v "$PWD/scripts:/scripts:ro" \
  -v "$PWD/backups:/backups" \
  -e ONEONE_DATABASE_URL='postgresql+psycopg://oneone:password@db:5432/oneone' \
  pgvector/pgvector:pg16 bash /scripts/backup.sh /backups
```

(Use `docker network ls` if your Compose project is not named `oneone`.)

### Restore

Restoring writes to the target database and is therefore explicit:

```bash
# Fresh/empty target database:
ONEONE_DATABASE_URL='postgresql+psycopg://oneone:password@db.example.com:5432/oneone' \
  scripts/restore.sh --yes ./backups/oneone-20261106T120000Z.dump

# Replace objects in a non-empty target database (DESTRUCTIVE):
ONEONE_DATABASE_URL='postgresql+psycopg://oneone:password@db.example.com:5432/oneone' \
  scripts/restore.sh --clean --yes ./backups/oneone-20261106T120000Z.dump
```

Safety behavior:

- `--yes` is always required.
- A non-empty target database is refused unless `--clean` is supplied.
- `--clean` uses `pg_restore --clean --if-exists` and drops existing objects.
- The restore runs with `--single-transaction`, so a failed restore rolls back.
- The dump is validated with `pg_restore --list` before touching the database.

Before restoring into production:

1. Stop the backend (or put the deployment in maintenance) so it cannot write
   during the restore.
2. Back up the current database, even if it is broken.
3. Restore into a fresh database first when possible and verify it.
4. Start the backend and check `/healthz` and the Alembic revision.
5. Re-enter integration credentials if the restore crosses a
   `ONEONE_SECRET_KEY` change (see below).

### What backups do and do not include

Included: schema, data, indexes, and the `vector` extension declaration for the
database.

Not included:

- PostgreSQL roles, passwords, and `pg_hba.conf`; create the role/database before
  restoring.
- The `.env` file or any secret values stored outside the database.
- Object storage, uploaded files outside Postgres, audio model files, or container
  images.
- Backup rotation/retention, off-site copies, encryption-at-rest, or restore
  drills. These must be implemented by your platform; the scripts are building
  blocks. Application data retention is separate and is covered in
  [Data retention and purge](#data-retention-and-purge).

The dump contains password hashes and encrypted integration credentials. Treat
every dump as a production secret: restrict permissions, encrypt it at rest, and
do not copy it to unmanaged machines.

## Data retention and purge

Workspace retention is stored in `workspaces.retention_days` and exposed through
`/api/v1/data/retention`:

- `GET /api/v1/data/retention` is available to any workspace member.
- `PATCH /api/v1/data/retention` (`{"retention_days": 90}`, 1–3650) requires the
  owner or an admin.
- Retention applies to conversations by `started_at`, not to campaigns, end users,
  knowledge, or configuration.

Manual data operations under `/api/v1/data` require the owner or an admin:

| Endpoint | Effect |
| --- | --- |
| `GET /api/v1/data/export` | Downloads a tenant-scoped JSON archive with secret-shaped values redacted |
| `POST /api/v1/data/purge` | Deletes a scope: `conversations`, `end_users`, `campaigns`, `knowledge`, or `all` |

A purge requires a `confirmation` string equal to the workspace name or
`PURGE <workspace name>`. `all` deletes customer activity (conversations, runtime
sessions, tool calls, calls, issues, analytics, webhook deliveries, end users,
campaigns, and knowledge) while keeping the workspace, users, and configuration.

### Scheduled retention

Retention is enforced by a separate, idempotent command rather than an in-process
scheduler:

```bash
# Against the running Compose deployment:
docker compose exec backend python -m app.retention

# Or from a checkout with database access:
cd backend
ONEONE_DATABASE_URL='postgresql+psycopg://oneone:...@127.0.0.1:5432/oneone' \
  uv run python -m app.retention
```

The command reads every workspace's `retention_days`, deletes conversations older
than the cutoff along with their runtime sessions and tool calls, unlinks calls and
issues instead of deleting them, and prints a JSON summary of per-workspace counts.
It deletes nothing else.

Schedule it from cron, a systemd timer, or a Kubernetes CronJob (daily is a
reasonable default). Do not run overlapping invocations: there is no advisory lock,
so concurrent runs could contend on the same rows. A workspace with
`retention_days < 1` is skipped and logged rather than treated as "keep forever".

## Logs and request IDs

The backend logs plain text to stdout/stderr with this format:

```text
%(asctime)s %(levelname)s %(name)s %(message)s
```

Example request line:

```text
2026-11-06 12:00:00,123 INFO oneone.api GET /api/v1/agents -> 200 12.4ms request_id=4f2c9a1b7e3d5061
```

Request IDs:

- An incoming `X-Request-ID` header is reused; otherwise the API generates a
  16-character hex ID.
- The ID is returned in the `X-Request-ID` response header.
- Unhandled `500` responses include `{"detail":"Internal server error","request_id":"..."}`
  and log `Unhandled request failure request_id=...`.
- The ID is a correlation value, not an authentication token.

```bash
docker compose logs -f backend
docker compose logs --since=15m backend | grep request_id
```

There is no JSON log format, log shipper, retention policy, or external log
aggregation in this repository. Use your platform's log driver for collection and
retention.

## Secret rotation

### `ONEONE_SECRET_KEY`

Current implementation: `ONEONE_SECRET_KEY` is used only to derive the Fernet key
that encrypts `integrations.credentials_encrypted` values. It is **not** used to
sign session cookies.

- Rotating it makes existing encrypted integration credentials unreadable.
  Re-enter those credentials after rotation (or decrypt/re-encrypt them with a
  planned migration).
- Rotating it does **not** revoke existing sessions. Session tokens are random
  `oneone_sess_...` values stored as SHA-256 hashes in `auth_sessions`.
- To revoke sessions, delete the relevant `auth_sessions` rows (or all rows) and
  force users to sign in again. Rotate API keys and passwords separately.

Procedure:

1. Take a backup.
2. Put the deployment in maintenance if credential continuity matters.
3. Generate a new key and update `.env` / your secret manager.
4. Restart the backend.
5. Re-enter integration credentials.
6. Verify integrations and `/healthz`.

### `POSTGRES_PASSWORD`

Changing the database password requires updating the PostgreSQL role and the
`POSTGRES_PASSWORD` used by Compose. The `POSTGRES_PASSWORD` environment variable
is only applied when the database volume is first initialized; changing it later
does not change the existing role password. Rotate it with SQL (`ALTER ROLE ...
WITH PASSWORD ...`) or your database platform, then update the Compose environment
and restart the backend so `ONEONE_DATABASE_URL` is rebuilt.

### Provider and SMTP credentials

Twilio, Telnyx, LLM, embedding, and SMTP credentials are environment variables.
Update them in `.env` / your secret manager and restart the affected services.
There is no hot reload.

### Webhook signing secrets

Per-workspace webhook signing secrets are stored in the database and can be
rotated through the application's webhook rotation flow. They are independent of
`ONEONE_SECRET_KEY`.

## Rate limiting and scaling

Two limiters are **in-process** and per-replica:

- Login throttling: `ONEONE_LOGIN_MAX_ATTEMPTS` (default 8) per
  `ONEONE_LOGIN_WINDOW_SECONDS` (default 300), keyed by client IP and email.
- Public web-widget traffic: session creation is limited to 30 per hour per
  channel/IP, and messages to 60 per minute per session/IP.

Consequences:

- Limits are lost on restart and are not shared between processes.
- With N backend replicas, the effective global limit is roughly N times the
  configured limit, and a client can be throttled on one replica while succeeding
  on another.
- The supported deployment is a single backend replica.

Before scaling the backend horizontally:

1. Move both limiters to shared storage (for example Redis) or a gateway-level
   rate limiter.
2. Move migrations out of the per-replica entrypoint to a single job.
3. Ensure all replicas use the same `ONEONE_SECRET_KEY` and database.
4. Put the API behind a load balancer/reverse proxy and update
   `ONEONE_ALLOWED_HOSTS`, `ONEONE_CORS_ORIGINS`, and
   `ONEONE_TELEPHONY_WEBHOOK_BASE_URL` for the public hostname.
5. Scrape `/metrics` from every replica (or configure service discovery); the
   metrics registry is per process.
6. Confirm WebSocket/audio behavior through the proxy (connection timeouts,
   forwarded headers, and sticky routing if your proxy requires it).

The frontend can be scaled independently because it is stateless, provided
`NEXT_PUBLIC_ONEONE_API_URL` points at a stable API endpoint. Campaign dialing is
request-driven (no background worker or queue), so a long `/campaigns/{id}/run`
request occupies an API worker; keep campaign batch sizes small or add a worker
before increasing concurrency.

## What this repository does not cover

These are explicitly out of scope today:

- **No external metrics or tracing backend.** The API exposes an in-process
  Prometheus-format `/metrics` endpoint, but there is no Prometheus server,
  OpenTelemetry exporter, distributed tracing, dashboard, or alerting integration
  in this repository.
- **No automated backup schedule, retention, off-site replication, or restore
  drills.** `scripts/backup.sh` and `scripts/restore.sh` are manual building
  blocks.
- **No high availability or failover.** One database and one supported backend
  replica; no leader election, queue, or worker pool.
- **No shared rate limiter.** See the single-instance caveat above.
- **No PostgreSQL application test suite.** `backend/tests` uses in-memory SQLite
  fixtures; CI runs the migration path against pgvector but does not run the API
  tests against Postgres.
- **No dependency, container, or secret scanning, SBOM, image signing, or
  deployment/CD pipeline.** CI only runs lint, tests, migration verification, and
  the frontend typecheck/build.
- **No TLS termination, WAF, DDoS protection, or reverse-proxy configuration.**
  Terminate TLS in front of the frontend/API and set `ONEONE_COOKIE_SECURE=true`.
- **No secret manager integration.** Secrets are environment variables / `.env`.
- **No guaranteed RPO/RTO.** Define these with your backup and platform strategy.
- **No load, soak, or disaster-recovery testing.**
- **No in-process retention scheduler.** Workspace `retention_days` and the
  `/api/v1/data` endpoints are implemented, and `python -m app.retention` enforces
  retention, but the command must be scheduled externally (cron, systemd timer, or
  a Kubernetes CronJob). See [Data retention and purge](#data-retention-and-purge).

## Deployment checklist

1. Back up the current database.
2. Update `.env` / secret manager; confirm `ONEONE_SECRET_KEY`,
   `POSTGRES_PASSWORD`, `ONEONE_FRONTEND_URL`, and
   `NEXT_PUBLIC_ONEONE_API_URL`.
3. Validate the rendered Compose file (requires `ONEONE_SECRET_KEY`):
   `ONEONE_SECRET_KEY=... docker compose config --quiet`.
4. Build and start: `docker compose up -d --build`.
5. Wait for `docker compose ps` to show healthy services.
6. Check `curl -fsS http://localhost:8000/healthz`.
7. Check `docker compose exec backend alembic current`.
8. Sign in and run a real read/write smoke test; check backend logs for
   `request_id` and unexpected `500`s.
9. Keep the previous image tag and database backup available for rollback.

## Incident quick reference

| Symptom | First checks |
| --- | --- |
| Backend never becomes healthy | `docker compose logs backend`; migration failure, bad `ONEONE_DATABASE_URL`, or database not ready |
| `/healthz` returns `503` | Database reachability, credentials, connection limits, `pg_isready` |
| `500` response | Use the response `X-Request-ID` / body `request_id` to find the stack trace in backend logs |
| Login returns `429` | In-process limiter; wait for `Retry-After`, or restart only if you accept losing limiter state |
| Integration credentials fail after key change | Old `ONEONE_SECRET_KEY` was replaced; restore the old key or re-enter credentials |
| Frontend calls the wrong API | Rebuild the frontend with the correct `NEXT_PUBLIC_ONEONE_API_URL`; it is build-time |
| Restore fails partway | The restore uses a single transaction and rolls back; fix the target/role/extension and retry |
