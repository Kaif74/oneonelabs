# Verification workflow

From the repository root, run frontend types/build and the backend deterministic suite.
Use a separate Next output directory when a developer server owns `.next`:

```powershell
npm run typecheck
$env:ONEONE_NEXT_DIST_DIR='.next-verification'
npm run build
cd backend
uv run pytest -p no:cacheprovider
uv run ruff check app tests ../scripts
```

## PostgreSQL and Redis

The verification Compose project uses disposable PostgreSQL tmpfs and localhost-only test
ports 55432/56379. Credentials in that file are public test fixtures and must never be used
for a customer installation. It has no cloud dependencies.

```powershell
docker compose -f docker-compose.test.yml up -d --wait
cd backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_migration:local-verification-only@127.0.0.1:55432/oneone_test'
uv run alembic upgrade head
cd ..
Get-Content backend/tests/provision_test_role.sql | docker compose -f docker-compose.test.yml exec -T db psql -U oneone_migration -d oneone_test -v ON_ERROR_STOP=1
cd backend
$env:ONEONE_TEST_DATABASE_URL='postgresql+psycopg://oneone_app:local-app-verification-only@127.0.0.1:55432/oneone_test'
$env:ONEONE_TEST_REDIS_URL='redis://127.0.0.1:56379/0'
uv run pytest tests/test_postgres_isolation.py tests/test_shared_limits.py -p no:cacheprovider
```

Provision the test role after migrations finish; the provisioning script can be rerun
to restore grants after rebuilding the disposable database. The test asserts the database name,
runtime role, lack of superuser/schema rights, tenant joins/aliases, cross-tenant writes
and concurrent Redis admission. Default deterministic runs skip external-service tests
unless those explicit URLs are supplied. Repeat schema downgrade/upgrade only against
this disposable test database, never a customer database.

For wire-level proxy checks, run a verification backend on 8100 using that restricted
database role, `ONEONE_AUTO_CREATE_TABLES=false`, a disposable `ONEONE_SECRET_KEY`,
`ONEONE_FRONTEND_URL=http://127.0.0.1:3101` and the test Redis. In another shell start
Next dev with `ONEONE_API_URL=http://127.0.0.1:8100/api/v1`,
`ONEONE_NEXT_DIST_DIR=.next-verification` and `--hostname 127.0.0.1 --port 3101`. Then run:

```powershell
backend/.venv/Scripts/python.exe scripts/smoke_same_origin.py
```

This creates a disposable local QA workspace, verifies an HttpOnly session cookie,
agent creation, private-endpoint rejection and a ticket-authenticated WebSocket
ready/ping/end exchange through the real Next proxy. It does not call any external AI
provider. Stop verification servers and use `docker compose -f docker-compose.test.yml down`
after testing. PostgreSQL tmpfs contents are disposable.

## What deterministic tests establish

The BYOK tests exercise encrypted storage, masked read/export/validation responses,
credential rotation/audits, workspace and role checks, endpoint policy, ticket expiry,
transport/origin/authentication checks and replay rejection. HTTP/SSE and Deepgram socket
test doubles exercise knowledge-backed replies, tool assembly/execution, PCM transport
and persisted session results. They do not qualify actual speech, microphone behavior,
English/Hindi accents, Internet latency or carrier calls.

The browser automation host was unavailable during this implementation. Visual UI and
microphone permission/playback checks remain pending. Real provider credentials/credit
and the separately approved AWS/carrier budget are also unavailable. Follow the release
checklist in `IMPLEMENTATION_STATUS.md`; build/test success does not constitute certification.
