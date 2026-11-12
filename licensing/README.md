# OneOne Licensing Service

Separately deployable service that issues 7-day/30-day passes, binds each pass
to one installation, signs a local-verifiable Ed25519 entitlement, and renews
access. It owns its database and signing keyring and never receives provider
credentials, transcripts, recordings, knowledge content, or agent configuration.

See `../docs/LICENSING.md` for the full contract and `DESIGN.md` for the build
design. The customer application lives in `../backend/app/licensing/`.

## Local development

```powershell
cd licensing
uv sync
uv run python -m license_service.cli keygen --kid lic-2026-01 --out-dir .license-keys
# Keep .license-keys/private-keys.json secret; .license-keys is git-ignored.
$env:ONEONE_LICENSE_SIGNING_KEYRING_FILE="$PWD/.license-keys/private-keys.json"
$env:ONEONE_LICENSE_ADMIN_TOKEN='<at-least-32-random-characters>'
$env:ONEONE_LICENSE_DATABASE_URL='sqlite:///./licensing-dev.db'
uv run python -m license_service.cli init-db
uv run uvicorn license_service.api:app --host 127.0.0.1 --port 8100
```

Issue a pilot pass. The token is printed once to stdout and is stored only as a
SHA-256 hash:

```powershell
uv run python -m license_service.cli issue-pass --days 7 --note "pilot"
```

Activate it from a machine that represents the installation:

```powershell
curl.exe -s -X POST http://127.0.0.1:8100/api/v1/activate `
  -H "Content-Type: application/json" `
  -d '{"token":"oneone_act_...","installation_id":"inst_<32 hex>","request_id":"<8-128 url-safe chars>"}'
```

Renew with a new pass token; the service decides between extending an active
entitlement and starting from renewal activation:

```powershell
curl.exe -s -X POST http://127.0.0.1:8100/api/v1/renew `
  -H "Content-Type: application/json" `
  -d '{"token":"oneone_act_...","installation_id":"inst_<32 hex>","request_id":"<8-128 url-safe chars>"}'
```

`GET /healthz` reports database and keyring readiness. Administrative endpoints
under `/admin/v1` require `Authorization: Bearer $ONEONE_LICENSE_ADMIN_TOKEN`.

## Key rotation

1. `keygen --kid lic-2026-02 --out-dir .license-keys-2026-02` (or edit the
   keyring to add `private_keys["lic-2026-02"]`).
2. Publish the new public key to every customer installation and verify it loads.
3. Set `ONEONE_LICENSE_ACTIVE_KID=lic-2026-02` and restart the service.
4. Keep the old public key trusted until all entitlements it signed expire.

Old entitlements are never re-signed. Unknown keys are rejected.

## Backups

Back up the service database and the private keyring separately and encrypted.
Restore the service and keyring before a customer database restore. Previously
issued entitlements verify offline for their full remaining term.

## Compose

```powershell
$env:LICENSING_POSTGRES_PASSWORD='<random>'
$env:ONEONE_LICENSE_ADMIN_TOKEN='<at-least-32-random-characters>'
$env:ONEONE_LICENSE_KEYRING_DIR='C:\secure\licensing'
docker compose up -d --build
```

The keyring directory must contain `licensing-keyring.json` in the keyring
format, mode `0600` (on Linux), and must not be readable by the customer host.

## Tests

```powershell
uv run pytest
uv run ruff check .
```

Set `ONEONE_TEST_POSTGRES_URL` (for example
`postgresql+psycopg://oneone:pw@127.0.0.1:5432/oneone_licensing`) to include the
PostgreSQL migration checks.
