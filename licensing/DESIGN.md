# Licensing foundation — implementation design (working note)

Status: implementation baseline. The customer-facing description lives in
`docs/LICENSING.md`; this file is the build contract for the separate service
and the customer verifier.

## Product boundary

* A pass is a prepaid 7-day or 30-day entitlement. A pass is issued by the
  operator, activated once against one installation, and consumed by exactly
  one activation or renewal.
* The separately deployed licensing service owns pass issuance, installation
  bindings, renewal state, and the private signing key. It has its own
  database. It never receives provider credentials, transcripts, recordings,
  knowledge content, or agent configuration.
* The customer installation stores its installation identity, the signed
  entitlement, and a monotonic last-observed clock in its own database. It
  receives only public verification keys.
* Local verification works while the licensing service is unavailable.
* Expiry enforcement at preview/inbound/campaign admission is a later slice.
  This slice provides the shared local evaluator those checks will call.

## Pass durations and time

* Durations are seven or thirty consecutive 24-hour periods.
* Activation success time `t0` (licensing-service UTC clock) starts the pass.
  `exp = t0 + days * 86400` exactly, in epoch seconds.
* An entitlement is time-valid when `nbf <= now < exp`; `exp` is exclusive.
  A five-minute clock-skew tolerance applies to `nbf` only.
* Active renewal: `exp = current_exp + days * 86400`, `nbf = renewal_now`.
* Expired renewal: `exp = renewal_now + days * 86400`, `nbf = renewal_now`.
* Repeated activation/renewal returns the original entitlement and never
  extends access again.

## Signed entitlement (v1)

Compact JWS profile over Ed25519, defined in
`license_service/contract.py`:

```
base64url({"alg":"EdDSA","kid":"<kid>","typ":"oneone-entitlement+jws"})
"."
base64url(canonical-json(claims))
"."
base64url(ed25519-signature)
```

Canonical JSON is sorted keys, separators `,`/`:`, ASCII escapes. Claims:

| claim | type | meaning |
| --- | --- | --- |
| `v` | int | `1` |
| `typ` | string | `oneone-entitlement` |
| `ent` | string | `ent_` + 32 hex, unique entitlement identity |
| `iid` | string | `inst_` + 32 hex installation identity |
| `pass` | string | `pass_` + 32 hex pass identity |
| `kid` | string | signing key id; must equal the header `kid` |
| `iat` | int | issue time, UTC epoch seconds |
| `nbf` | int | activation time, UTC epoch seconds |
| `exp` | int | exclusive expiry, UTC epoch seconds |
| `days` | int | `7` or `30`, purchased duration |
| `rel` | string | release entitlement, e.g. `oneone-1` |
| `iss` | string | `oneone-licensing` |
| `renewed_from` | string, optional | previous `ent` for a renewal |

Verification rejects: malformed base64/JSON, wrong `alg`/`typ`/`iss`/`v`,
missing or mistyped claims, invalid id prefixes, `days` outside 7/30,
`exp <= nbf`, unknown `kid`, header/claim `kid` mismatch, and bad signatures.
Time validity and installation matching are evaluated after verification.

## Key management

Service keyring file (`ONEONE_LICENSE_SIGNING_KEYRING_FILE`, mode 0600, never
in the image or repository):

```json
{
  "active_kid": "lic-2026-01",
  "private_keys": {
    "lic-2026-01": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"
  }
}
```

Customer public key set (`ONEONE_LICENSE_PUBLIC_KEYS_FILE`, or
`ONEONE_LICENSE_PUBLIC_KEYS` as a JSON object of `kid -> base64url raw key`):

```json
{
  "keys": [
    {"kid": "lic-2026-01", "public_key": "<base64url raw 32-byte key>"}
  ]
}
```

Rotation: add the new key pair, switch `active_kid`, publish the new public key
to customers before the first signature with it, keep old public keys until
all entitlements signed by them expire. Rotation never re-signs old
entitlements. Unknown keys are rejected.

The CLI `keygen` writes `private-keys.json` (0600) and `public-keys.json`.

## Licensing service

Directory: `licensing/`, package `license_service`, own Alembic migrations,
own database URL. No imports from `backend/`.

### Configuration (`license_service/config.py`, prefix `ONEONE_LICENSE_`)

| setting | default | notes |
| --- | --- | --- |
| `environment` | `development` | `production` enables fail-closed validation |
| `database_url` | `sqlite:///./licensing.db` | independent persistence |
| `admin_token` | `""` | required; bearer token for `/admin/v1` |
| `signing_keyring_file` | `""` | required to sign; path to keyring JSON |
| `active_kid` | `""` | optional override of `active_kid` |
| `release` | `oneone-1` | default release entitlement for issued passes |
| `pass_token_prefix` | `oneone_act_` | activation token prefix |
| `max_request_bytes` | `16384` | request body cap |
| `activation_rate_limit` | `60` | per-IP attempts per minute |

Model validation refuses `environment=production` without an admin token,
signing keyring, and non-SQLite database URL. Startup also verifies the
keyring loads and the active key exists.

### Persistence

`licensing_passes`

* `id` (PK, `pass_...`), `token_hash` (unique, sha256 hex), `days`, `release`,
  `note`, `status` (`issued`|`activated`|`revoked`), `issued_by`, `issued_at`,
  `activated_at`, `expires_at`, `installation_id` (indexed), `entitlement_id`,
  `revoked_at`, `revoked_reason`.

`licensing_entitlements`

* `id` (PK, `ent_...`), `pass_id` (unique FK), `installation_id` (indexed),
  `previous_entitlement_id`, `kid`, `signed_entitlement` (text), `days`,
  `release`, `issued_at`, `not_before`, `expires_at` (indexed), `created_at`.

`licensing_installations`

* `installation_id` (PK), `current_entitlement_id`, `current_expires_at`,
  `created_at`, `updated_at`, `last_seen_at`. This row is the serialization
  point for renewal.

`licensing_idempotency`

* `installation_id` + `request_id` (composite PK), `operation`,
  `pass_id`, `entitlement_id`, `created_at`. A reused request id with a
  different operation/pass is `409 request_id_conflict`.

### Transaction semantics

`activate(token, installation_id, request_id)`:

1. Validate id formats and request id (max 128 chars, non-empty).
2. Begin a write transaction (SQLite `BEGIN IMMEDIATE`; PostgreSQL row locks).
3. Find pass by `sha256(token)`. Missing -> `404 invalid_token`.
4. Revoked -> `410 pass_revoked`.
5. Bound to a different installation -> `409 installation_mismatch`.
6. Bound to this installation -> return the stored entitlement with
   `replayed=true`.
7. Idempotency key collision with a different pass/operation ->
   `409 request_id_conflict`.
8. Create `ent` and claims (`iat=nbf=now`, `exp=now+days*86400`,
   `renewed_from=None`), sign, insert entitlement, bind pass, upsert
   installation state to the new expiry, store idempotency row, commit.
9. Any `IntegrityError` is rolled back and the operation re-reads; a
   concurrent winner is returned as `replayed=true`.

`renew(token, installation_id, request_id)`:

1. Same validation and pass rules. A bound pass returns its original
   entitlement (replayed) only for the same installation.
2. The installation must already have a current entitlement, else
   `409 activation_required`.
3. Serialize on `licensing_installations` (row lock / SQLite write lock).
4. `base = current_expires_at if current_expires_at > now else now`;
   `exp = base + days*86400`, `nbf=iat=now`, previous entitlement recorded.
5. Sign, insert, update state, idempotency, commit. Retries return the same
   entitlement.

Revocation stops future activation/renewal. It cannot retract an already
issued offline entitlement; document that limitation.

### API

Public, no browser CORS:

* `POST /api/v1/activate` and `POST /api/v1/renew`
  body `{"token": "...", "installation_id": "inst_...", "request_id": "..."}`.
  Response `{"entitlement", "entitlement_id", "pass_id", "installation_id",
  "days", "release", "kid", "issued_at", "activated_at" (=nbf), "expires_at",
  "renewed_from", "replayed"}` with ISO-8601 UTC timestamps. No token echo.
* `GET /healthz` checks DB and keyring.

Admin (`Authorization: Bearer <admin_token>`, constant-time compare):

* `POST /admin/v1/passes` `{days, note?, release?}` -> pass id + one-time
  activation token. Token is never stored in plaintext and never logged.
* `GET /admin/v1/passes` list (no token/hash).
* `GET /admin/v1/passes/{id}` details (no token/hash).
* `POST /admin/v1/passes/{id}/revoke` `{reason}`.
* `GET /admin/v1/installations/{installation_id}` current binding summary.

Validation errors must not echo the request body (activation tokens).
Catch `RequestValidationError` and return loc/type/msg only.

### CLI

`python -m license_service.cli ...`

* `init-db`
* `keygen --kid KID --out-dir DIR [--force]`
* `issue-pass --days 7|30 [--note TEXT] [--release REL] [--issued-by NAME]`
  prints JSON with `pass_id`, `token` (stdout only), `days`, `release`.
* `list-passes [--status ...]`
* `show-pass PASS_ID`
* `revoke-pass PASS_ID --reason TEXT`
* `show-installation INSTALLATION_ID`

Logs contain pass ids and operations, never tokens or hashes.

### Deployment

* `licensing/Dockerfile` with the service only; no customer code.
* `licensing/docker-compose.yml` runs the service and its own Postgres.
* Signing keyring and admin token are mounted/injected at runtime, not baked.
* `licensing/README.md` documents local startup and smoke checks.

## Customer application

Package `backend/app/licensing/`, route `backend/app/api/routes/license.py`.

### Configuration (prefix `ONEONE_`)

| setting | default | notes |
| --- | --- | --- |
| `license_service_url` | `""` | e.g. `https://license.example.com`; empty disables remote calls |
| `license_public_keys` | `{}` | JSON map `kid -> base64url/PEM`, for development |
| `license_public_keys_file` | `""` | preferred in production |
| `license_required_release` | `oneone-1` | release entitlement required for admission |
| `license_clock_tolerance_seconds` | `300` | backward-clock and `nbf` tolerance |
| `license_http_timeout_seconds` | `10` | activation/renewal timeout |
| `license_dev_mode` | `false` | explicit development fallback; refused in production |
| `license_admin_emails` | `[]` | deployment-wide administrator allowlist; production fails closed (`503 admin_unconfigured`) while empty |

Public keys are loaded once (cached) and never written to logs. If no keys are
configured, a locally stored entitlement cannot be verified: status is
`invalid` with `unknown_key`-style reason `verification_unconfigured`.

### Installation identity

`app_license_identity` (single row, PK `"installation"`):

* `installation_id` (`inst_` + 32 hex, unique, generated with
  `secrets.token_hex(16)` on first use), `current_entitlement_id`,
  `last_observed_at`, `clock_anomaly_at`, `created_at`, `updated_at`,
  `rotated_at`, `previous_installation_id`.

Creation is race-safe: insert, catch `IntegrityError`, re-read. There is no
environment override; backup/restore of the customer database preserves the
identity. If the database is lost, the operator rotates the identity and the
licensing service issues a replacement pass.

`app_license_entitlements` stores the signed artifact plus parsed metadata:
`id`, `installation_id`, `pass_id`, `key_id`, `days`, `release`,
`signed_entitlement`, `issued_at`, `not_before`, `expires_at` (indexed),
`received_at`, `renewed_from`.

### Local evaluation

`evaluate_entitlement(signed, *, installation_id, public_keys, now,
last_observed_at, required_release, clock_tolerance, dev_mode=False)` is pure
and performs no I/O. Order:

1. Missing artifact -> `missing` (or `development` when dev mode).
2. Contract verification -> `invalid` with the contract reason
   (`bad_signature`, `unknown_key`, `malformed`, ...).
3. Installation mismatch -> `invalid`, `installation_match=false`.
4. Backward clock: `now < last_observed_at - tolerance` -> `clock_anomaly`,
   `valid=false`, `clock_anomaly=true`.
5. `now < nbf - tolerance` -> `not_yet_valid`; `now >= exp` -> `expired`.
6. Otherwise `active`.
7. `release_eligible = release == required_release or release == "*"`.
   Validity and release eligibility are reported separately; admission will
   require both.

`LicenseDecision` exposes `status`, `reason`, `message`, `valid`,
`installation_match`, `clock_anomaly`, `release_eligible`, `entitlement_id`,
`pass_id`, `days`, `release`, `issued_at`, `activated_at`, `expires_at`,
`last_observed_at`, `tolerance_seconds`, `mode`.

Dev mode returns `status="development"`, `valid=true`, `mode="development"`,
and a message that licensing is not enforced. It is refused when
`environment=production`.

### Customer API

All routes are under `/api/v1/license` and require authentication.

* `GET /status` — any role. Returns the decision plus `installation_id`,
  `service_configured`, `checked_at`, `mode`, and no signed artifact, token,
  hash, or key material.
* `POST /activate` `{token}` — `owner` (and optional allowlist). Calls the
  remote service, stores the entitlement, returns status. Errors: `409`
  installation mismatch / already bound, `410` revoked, `503` service
  unreachable or unconfigured, `400` invalid token. Local state is unchanged
  on error.
* `POST /renew` `{token}` — same boundary. `409 activation_required` when this
  installation has no entitlement to renew.
* `POST /installation/rotate` `{confirm: "rotate-installation-identity"}` —
  owner boundary. Creates a new identity, keeps old entitlement rows for
  audit, clears `current_entitlement_id`, returns the new status. Document
  that the old license stops verifying and the operator must issue a new pass.
* No endpoint returns the activation token. The signed entitlement is not
  returned by default; backup of the customer database preserves it.

### Future admission hook

`app/licensing/service.py` exposes a read-only wrapper:

```python
decision = evaluate_local_license(session, settings, now=utcnow())
if not (decision.valid and decision.release_eligible):
    raise LicenseRequired(decision)
```

The wrapper performs no writes and no remote calls. Identity creation and the
monotonic last-observed update happen only in the status/activation service.

Document that preview/inbound creation and campaign dispatch must call this
before starting work, active calls are allowed to finish, login/data/export
stay available, and campaigns require explicit resume after renewal. Do not
wire enforcement in this slice.

## Required verification

Service tests: 7/30-day exact boundaries; tamper/wrong installation/unknown
key/malformed/unsupported format; activation replay; concurrent activation;
lost-response retry; active and expired renewal exactness; concurrent renewal
outcomes; service restart and backup restore; key rotation; admin auth; token
and private-key absence from logs/responses; CLI behavior; SQLite (and
PostgreSQL when `ONEONE_TEST_POSTGRES_URL` is set) migration up/down/up.

Customer tests: local verification with the service unreachable; expiry,
release, installation mismatch, clock anomaly; installation identity
persistence and rotation; owner/admin boundary; no token or key leakage;
customer SQLite migration up/down/up; contract parity with the service.

CI: add a licensing job (ruff + pytest), a licensing PostgreSQL migration
check, and customer migration downgrade/upgrade in the existing Postgres job.
