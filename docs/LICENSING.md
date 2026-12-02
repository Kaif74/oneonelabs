# Licensing foundation

Status: implementation baseline for administrative pilot passes. Checkout,
self-serve purchase, receipts, and runtime admission enforcement are later
slices. The implementation status matrix records exactly what is verified.

The licensing design is deliberately split in two:

| Component | Location | Trust boundary |
| --- | --- | --- |
| Licensing service | `licensing/` | Holds private signing keys, pass tokens (hashed), installation bindings, renewal state, and its own database |
| Customer application | `backend/app/licensing/` | Holds one installation identity, the signed entitlement, public verification keys, and a last-observed clock |

The service never receives provider credentials, transcripts, recordings,
knowledge content, or agent configuration. The customer application never
receives the private signing key, the admin token, or another installation's
activation token.

## Pass rules

- A pass is a prepaid **7-day or 30-day** entitlement issued by the operator.
- A pass is consumed by exactly one activation or renewal. It binds to exactly
  one installation.
- Activation success time `t0`, from the licensing service's UTC clock, starts
  the pass: `expires_at = t0 + days × 86,400` seconds.
- Durations are consecutive 24-hour periods, not calendar days. There is no
  daylight-saving adjustment.
- Validity is `not_before <= now < expires_at`; the expiry instant is
  exclusive.
- **Renewing active access** extends the current expiry:
  `expires_at = current_expiry + days × 86,400`.
- **Renewing expired access** starts at renewal activation:
  `expires_at = renewal_now + days × 86,400`.
- Repeated activation or renewal with the same pass returns the original
  entitlement and never extends access again. A retry after a lost response is
  therefore safe.
- Revocation stops future activation and renewal. It cannot retract an
  entitlement that is already installed and verifying offline.

## Signed entitlement format (v1)

A signed entitlement is a compact JWS profile over Ed25519:

```
base64url(header) "." base64url(payload) "." base64url(signature)
```

* Header: `{"alg":"EdDSA","kid":"<key id>","typ":"oneone-entitlement+jws"}`.
* Payload: canonical JSON (sorted keys, no whitespace, ASCII escapes).
* Signature: Ed25519 over the ASCII signing input
  `base64url(header) + "." + base64url(payload)`.
* The `cryptography` library supplies the Ed25519 implementation. This is the
  same primitive JOSE calls `EdDSA`; the envelope is pinned to one algorithm so
  `none`, HMAC, and algorithm-confusion attacks are impossible.

| Claim | Type | Meaning |
| --- | --- | --- |
| `v` | integer | Format version, `1` |
| `typ` | string | `oneone-entitlement` |
| `ent` | string | Entitlement identity, `ent_` + 32 hex |
| `iid` | string | Installation identity, `inst_` + 32 hex |
| `pass` | string | Pass identity, `pass_` + 32 hex |
| `kid` | string | Signing key id; must equal the header `kid` |
| `iat` | integer | Issue time, UTC epoch seconds |
| `nbf` | integer | Activation/valid-from time, UTC epoch seconds |
| `exp` | integer | Exclusive expiry, UTC epoch seconds |
| `days` | integer | Purchased duration, `7` or `30` |
| `rel` | string | Release entitlement, for example `oneone-1` |
| `iss` | string | `oneone-licensing` |
| `renewed_from` | string, optional | Previous entitlement id when this is a renewal |

Verification rejects malformed base64/JSON, an unsupported algorithm, type,
issuer, or version, missing or mistyped claims, invalid identity prefixes,
unsupported durations, `exp <= nbf`, an unknown key id, a header/claim key-id
mismatch, and any signature failure. Time validity, installation match, clock
anomalies, and release eligibility are evaluated locally after verification.

The canonical implementation is `licensing/license_service/contract.py`.
`backend/app/licensing/contract.py` is byte-identical, and CI fails if the two
copies drift. The customer verifier therefore uses the same parser and
signature rules as the signer.

## Key management and rotation

The licensing service loads its private keyring from a runtime file:

```json
{
  "active_kid": "lic-2026-01",
  "private_keys": {
    "lic-2026-01": "-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----\n"
  }
}
```

`ONEONE_LICENSE_SIGNING_KEYRING_FILE` points at it; `ONEONE_LICENSE_ACTIVE_KID`
optionally overrides `active_kid`. The file must be mode `0600`, owned by the
service account, mounted from a secret store, and absent from images,
repository history, and backups that leave the operator's control. The service
refuses to start in production without it.

Customer installations load only public keys, from
`ONEONE_LICENSE_PUBLIC_KEYS_FILE` (preferred) or the inline
`ONEONE_LICENSE_PUBLIC_KEYS` JSON object:

```json
{
  "keys": [
    {"kid": "lic-2026-01", "public_key": "<base64url raw 32-byte key>"}
  ]
}
```

Rotation procedure:

1. Generate a new key pair with `python -m license_service.cli keygen --kid <new>`.
2. Publish the new **public** key to every customer installation and confirm it
   is loaded (status must not report `unknown_key` for the new id).
3. Switch the service's `active_kid` and restart it.
4. Keep the previous public key trusted until every entitlement signed by it has
   expired; then remove it.

Old entitlements are never re-signed. An unknown or removed key is rejected;
there is no "trust the newest key" fallback.

## Activation and renewal semantics

An activation token is `oneone_act_` followed by 32 random bytes encoded as
base64url. The service stores only its SHA-256 hash and returns the token once
at issuance. Tokens are never written to logs, API responses after issuance, or
the customer database.

Activation request:

```json
{
  "token": "oneone_act_...",
  "installation_id": "inst_...",
  "request_id": "7b9f0d2f6a4c4b5e9f2d0c1a8e7b6d5c"
}
```

Activation outcomes:

| Condition | Result |
| --- | --- |
| Unknown token | `404 invalid_token` |
| Revoked pass | `410 pass_revoked` |
| Pass bound to another installation | `409 installation_mismatch` |
| Pass already bound to this installation | Original entitlement, `replayed=true` |
| Installation already has a current entitlement and a different pass is activated | `409 renewal_required`; the new pass stays unbound for renewal |
| Same request id reused with a different pass | `409 request_id_conflict` |
| Concurrent activation of the same token | Exactly one binding; other requests return the original entitlement |
| Concurrent activation of different passes | Serialized per installation; one succeeds and the other gets `409 renewal_required` |

Renewal uses the same request shape. It requires an existing current
entitlement for the installation (`409 activation_required` otherwise). Active
and expired renewal use the formulas above. Concurrent renewals serialize on
the installation row, so each distinct pass is applied exactly once and the
resulting expiry is the serialized sum of extensions. Repeating the same
request returns the stored result.

The service database is authoritative for activation/renewal state. Losing the
customer database does not let a customer re-activate a consumed pass; the
operator must issue a replacement (see recovery). Losing the licensing service
database loses bindings and renewal history; restore it from backup, because
issued offline entitlements remain valid but cannot be renewed without that
state.

## Local verification and clock handling

`backend/app/licensing/verify.py` exposes one pure function:

```python
decision = evaluate_entitlement(
    signed_entitlement,
    installation_id=...,
    public_keys=...,
    now=...,
    last_observed_at=...,
    required_release=...,
    clock_tolerance_seconds=300,
    dev_mode=False,
)
```

It performs no I/O. The customer status service loads the stored artifact,
evaluates it, and then advances `last_observed_at` monotonically.

Decisions:

| Status | Meaning |
| --- | --- |
| `active` | Signature valid, installation matches, `nbf <= now < exp` |
| `expired` | Signature and installation valid, `now >= exp` |
| `not_yet_valid` | Local clock is more than the tolerance before `nbf` |
| `clock_anomaly` | Local clock moved backwards by more than the tolerance |
| `missing` | No entitlement is installed |
| `invalid` | Malformed, tampered, unknown key, wrong installation, or unsupported format |
| `development` | Explicit `ONEONE_LICENSE_DEV_MODE=true` fallback, never in production |

Release eligibility is reported separately: `rel == required_release` or
`rel == "*"`. Admission code will require both a time-valid entitlement and
release eligibility. A license can be valid but not eligible for the running
release; that is deliberate.

Clock policy:

* The last observed UTC time is persisted on every authenticated status,
  activation, and renewal call.
* If `now < last_observed_at - 300 seconds`, the decision is `clock_anomaly`
  with `valid=false`, regardless of the entitlement's nominal dates.
* The same 300-second tolerance is applied to `nbf` to absorb normal NTP skew.
* The service's clock is authoritative for activation and renewal timestamps.

Limits: an administrator who controls the host can reset the database, restore
an old backup, stop the clock, or edit the stored timestamp. A gradual
backward drift below the tolerance is not detected, and forward clock changes
shorten the remaining validity. This is commercial enforcement, not a
tamper-proof hardware trust anchor. Mitigations are audit logs, periodic
status checks, a future online heartbeat, and monitoring for `clock_anomaly`
decisions. Document any incident rather than claiming it is impossible.

## Installation identity and recovery

The customer installation generates `inst_` + 32 random hex bytes on first use
and stores it in `app_license_identity` (a singleton row). The identity is part
of every entitlement and is required for local verification. It is not derived
from hardware, hostnames, or IP addresses.

Backups:

* Back up the customer database, which contains the installation identity and
  the signed entitlement.
* Back up the licensing service database, which contains pass bindings,
  renewal history, and current expiry.
* Back up the signing keyring separately and encrypted. Restoring the service
  database without the keyring still allows new issuance only after the key is
  restored; old entitlements verify against the public keys the customer
  already has.
* Restore order: licensing service database and keyring first, then the
  customer database. Previously issued entitlements remain valid offline for
  their full remaining term, even if the service is down.

The encrypted customer backup records the source installation id and the
observed entitlement/clock metadata in its authenticated manifest, and refuses
a restore whose target declares a different identity unless
`--allow-identity-change` is passed. A same-identity recovery preserves the
identity, the entitlement signature and the monotonic `last_observed_at`
high-water mark. A replacement restore adopts the target identity, clears the
entitlement pointer, and keeps the clock observation, so it can never reset an
expired pass or extend one silently. See
[backup and restoration](BACKUP_RESTORE.md). Private licensing signing keys are
never written to a customer backup.

Server loss or migration:

1. If the customer database survives, the installation identity and entitlement
   survive. Keep using them; no service call is needed until renewal.
2. If the customer database is lost, the identity is lost. On the new
   installation, an owner rotates the identity (Settings/API
   `POST /api/v1/license/installation/rotate` with the exact confirmation
   string). The old entitlement stops verifying.
3. The operator issues a replacement pass for the new installation with
   `issue-pass`. Activation tokens are stored hashed, so the original token
   cannot be recovered or rebound; reissuing is the supported path.
4. If only the licensing service database is lost, restore its backup. If the
   backup is also lost, issue replacement passes to affected installations.
   Previously installed entitlements continue to verify until expiry, but
   renewal cannot extend them without prior state.

`POST /api/v1/license/installation/rotate` is destructive and owner-only. It
keeps old entitlement rows for audit but clears the current pointer.

## Deployment-administrator boundary

License state and the installation identity are **installation-global**, so
administration is a deployment-wide authority, never a workspace role on its
own. The customer API exposes:

* `GET /api/v1/license/status` — any authenticated member.
* `POST /api/v1/license/activate` — deployment administrator.
* `POST /api/v1/license/renew` — deployment administrator.
* `POST /api/v1/license/installation/rotate` — deployment administrator.

There are two ways to designate a deployment administrator:

1. **First-owner setup (recommended)** — the host operator issues a one-time
   code for an existing account, and that account claims it at the same-origin
   `/setup` page. The claim stores the account's immutable user id in the
   `installation_administrator` singleton, so renaming or changing the account's
   email address cannot transfer authority.
2. **Legacy allowlist** — the account's current email appears in
   `ONEONE_LICENSE_ADMIN_EMAILS` (a JSON array of addresses). This path remains
   supported for existing installations and for recovery.

Either way the account must be authenticated interactively (not through a
workspace API key) and must hold at least the `admin` role in the workspace that
its session currently selects. The strongest workspace owner cannot administer
the installation unless one of the two paths designates it.

Precedence and failure rules:

* The two paths are alternatives: authority is granted when the persisted user
  id matches **or** the account's email is allowlisted. When a binding exists,
  a workspace owner that matches neither is denied `403 not_authorized`, even
  with an empty allowlist.
* With no persisted administrator and a non-empty allowlist, only listed
  addresses are authorized; a non-listed workspace owner is denied
  `403 not_authorized`.
* With neither path configured, production answers `503 admin_unconfigured` and
  performs no state change. This is the fail-closed rule that stops a public
  signup — which becomes a workspace owner — from becoming the installation
  administrator.
* Development only: with no administrator configured, the historical
  workspace-owner fallback is retained so existing local flows and single-host
  development keep working. It is not a production boundary.

### Issuing and claiming a setup code

Run the command inside the backend container after migrations, with the
installation's normal environment:

```bash
python -m app.installation_cli issue-code --email owner@example.com
```

The command prints the plaintext code exactly once on stdout. Only its SHA-256
digest, the intended immutable user id, an expiry, and consumption state are
stored. Deliver the code to the intended account through a private channel;
never put it in a URL, ticket, chat log, or the browser address bar.

The intended account signs in, opens `/setup`, selects a workspace it owns, and
submits the code. The claim:

* requires an interactive session and rejects workspace API keys;
* confirms the account owns the selected workspace;
* consumes the code, writes the administrator binding, and switches the session
  to the selected workspace in one transaction;
* produces exactly one winner when concurrent submissions race.

The code is submitted in the request body. It is never reflected in a response,
logged, or placed in a URL. The page reports only whether a code is pending and
when it expires. After the claim, the same page becomes the guided installation
wizard. It derives every step from current server state: verify the public
HTTPS URLs and pass admission, connect providers and publish the release that
will take calls, then route a carrier-verified number and start an inbound voice
diagnostic. The diagnostic uses an expiring keypad code and verifies that the
agent hears the caller and Twilio plays back the reply. The wizard opens only for
the interactive deployment administrator. Follow the call steps in the
[operations guide](operations.md#installation-administration).

### Replacement and recovery

1. **Expired or lost code** — re-run `issue-code` for the same account. Issuing
   a replacement deletes any outstanding unconsumed code for that account, so
   the previous code stops working immediately.
2. **Different account** — issue a code for the new account and claim it. If an
   administrator is already bound, run
   `python -m app.installation_cli clear-administrator --confirm clear-installation-administrator`
   first; the claim refuses to overwrite an existing binding.
3. **Recovery with host access** — if the bound account is lost, an operator
   with host access runs
   `python -m app.installation_cli clear-administrator --confirm clear-installation-administrator`
   to remove the binding and any outstanding setup codes, issues a code for a
   recovered account, and has that account claim it. Alternatively, set
   `ONEONE_LICENSE_ADMIN_EMAILS` and restart; the allowlist still works while no
   binding exists.
4. **Backup restore** — the binding is ordinary database state and is restored
   unchanged. Outstanding setup codes are invalidated during post-restore
   quarantine, so a code captured in an archive cannot be claimed later. Issue a
   fresh code after a restore if the administrator needs to change.

There is no self-service escalation path, and the public signup flow never
grants installation administration.

The licensing service's `/admin/v1` API uses a separate bearer token,
`ONEONE_LICENSE_ADMIN_TOKEN`, compared in constant time. It is not a customer
credential, is never accepted by the customer API, and must not be placed in
the customer image or browser bundle. For pilots the CLI is the recommended
issuance path.

## Service API

`POST /api/v1/activate` and `POST /api/v1/renew` accept the activation request
shape above and return:

```json
{
  "entitlement": "<compact signed entitlement>",
  "entitlement_id": "ent_...",
  "pass_id": "pass_...",
  "installation_id": "inst_...",
  "days": 7,
  "release": "oneone-1",
  "kid": "lic-2026-01",
  "issued_at": "2026-11-12T10:00:00Z",
  "activated_at": "2026-11-12T10:00:00Z",
  "expires_at": "2026-11-19T10:00:00Z",
  "renewed_from": null,
  "replayed": false
}
```

`activated_at` is the entitlement's `nbf`. The response never echoes the
activation token.

Activation and renewal attempts are throttled per client IP with an
in-process sliding window (`ONEONE_LICENSE_ACTIVATION_RATE_LIMIT`, default 60
per minute). This is single-instance protection only; a multi-replica
deployment should also throttle at the edge. Tokens are 256-bit random values,
so the limit bounds abuse rather than protecting a guessable secret.

`/admin/v1`:

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/admin/v1/passes` | Issue a 7/30-day pass and return its one-time token |
| `GET` | `/admin/v1/passes` | List passes without tokens or hashes |
| `GET` | `/admin/v1/passes/{id}` | Pass detail without token or hash |
| `POST` | `/admin/v1/passes/{id}/revoke` | Stop future activation/renewal |
| `GET` | `/admin/v1/installations/{id}` | Current binding and expiry |

## Customer API

All routes require authentication and live under `/api/v1/license`.

`GET /status` returns the decision, installation id, `service_configured`,
`mode`, and `checked_at`. It never returns the signed artifact, activation
tokens, token hashes, or key material. Example:

```json
{
  "mode": "licensed",
  "licensed": true,
  "admission_allowed": true,
  "admission_reason": "active",
  "admission_message": "License is active.",
  "status": "active",
  "reason": "active",
  "message": "License is active",
  "installation_id": "inst_...",
  "entitlement_id": "ent_...",
  "pass_id": "pass_...",
  "days": 7,
  "release": "oneone-1",
  "required_release": "oneone-1",
  "release_eligible": true,
  "installation_match": true,
  "issued_at": "2026-11-12T10:00:00Z",
  "activated_at": "2026-11-12T10:00:00Z",
  "expires_at": "2026-11-19T10:00:00Z",
  "seconds_remaining": 604800,
  "clock": {
    "anomaly": false,
    "last_observed_at": "2026-11-12T10:00:00Z",
    "tolerance_seconds": 300
  },
  "service_configured": true,
  "checked_at": "2026-11-12T10:00:00Z"
}
```

Activation, renewal, and rotation return the same status shape on success.
Errors use `{"detail": "...", "code": "..."}` with `400`, `401`, `403`, `409`,
`410`, `422`, or `503` and never echo the submitted token. Stable codes
include `invalid_token`, `pass_revoked`, `installation_mismatch`,
`renewal_required`, `activation_required`, `verification_failed`,
`service_unavailable`, `confirmation_required`, `admin_unconfigured`, and
`not_authorized`.
License responses carry `Cache-Control: no-store`.

## Startup

The licensing service is independent of the customer installation.

```powershell
cd licensing
uv sync
uv run python -m license_service.cli keygen --kid lic-2026-01 --out-dir .license-keys
# Keep .license-keys/private-keys.json secret and outside the repository.
$env:ONEONE_LICENSE_SIGNING_KEYRING_FILE="$PWD/.license-keys/private-keys.json"
$env:ONEONE_LICENSE_ADMIN_TOKEN='<at-least-32-random-characters>'
$env:ONEONE_LICENSE_DATABASE_URL='sqlite:///./licensing-dev.db'
uv run alembic upgrade head
uv run uvicorn license_service.api:app --port 8100
```

Issue a pilot pass (the token is printed once, on stdout):

```powershell
uv run python -m license_service.cli issue-pass --days 7 --note "pilot"
```

Customer installation:

```powershell
cd backend
uv sync
$env:ONEONE_LICENSE_SERVICE_URL='http://127.0.0.1:8100'
$env:ONEONE_LICENSE_PUBLIC_KEYS_FILE="$PWD/../licensing/.license-keys/public-keys.json"
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

With `ONEONE_LICENSE_DEV_MODE=true` (never in production), the customer status
reports `status="development"` and `message` states that licensing is not
enforced. No entitlement is fabricated or persisted in that mode.

Compose deployment for the service: `licensing/docker-compose.yml`, with the
keyring and admin token supplied as runtime secrets. The customer Compose file
adds the `ONEONE_LICENSE_*` customer variables and never enables dev mode.

## Verification

```powershell
cd licensing
uv run pytest
uv run ruff check .

cd ../backend
uv run pytest
uv run ruff check app tests ../scripts
# Real-process end-to-end check; needs both virtual environments.
uv run python ../scripts/license_smoke.py
```

Set `ONEONE_TEST_POSTGRES_URL` to include the PostgreSQL migration and
advisory-lock concurrency checks.

The required cases are listed in `licensing/DESIGN.md`: exact 7/30-day
boundaries, tampering, wrong installation, unknown key, malformed and
unsupported formats, replay, concurrent activation, lost responses, active and
expired renewal, concurrent renewals, outage verification, clock anomalies,
key rotation, restart, backup restore, administrator authorization, secret
absence, and migration upgrade/downgrade/upgrade on SQLite and PostgreSQL.

## Runtime admission and expiry enforcement

New AI work is admitted only through `backend/app/licensing/admission.py`, which
wraps the pure local evaluator. Admission requires `decision.valid` **and**
`decision.release_eligible`, except for the explicit development fallback
(`ONEONE_LICENSE_DEV_MODE=true`, refused in production). It performs no network
I/O, so a licensing-service outage neither admits nor blocks new work by itself;
the last locally verified entitlement decides.

Admission is evaluated **once, when new work is created**:

| Entry point | Behaviour when not admitted |
| --- | --- |
| Authenticated runtime session (`POST /api/v1/runtime/sessions`, preview or live) | `403` `{detail, code, reason, retryable}` before any session/conversation row is created. |
| Public web channel session (`POST /api/v1/public/channels/{id}/sessions`) | `403` with the same stable body. |
| Scripted evaluation (`POST /api/v1/tests/{id}/run`, batch run) | `403`; no runtime session or provider call is created. |
| Inbound carrier call (`/telephony/twilio/inbound`) | The call is recorded as `missed` and TwiML returns the configured human destination or spoken unavailable message; no AI session is admitted. |
| Individual outbound dial (`/telephony/numbers/{id}/test-call`) | Rechecked immediately before the carrier request; `403` and no call row/carrier request. |
| Campaign dispatch (`/campaigns/{id}/run`, `/campaigns/{id}/dial`) | Rechecked before every dial; the campaign is set `paused` with `pause_reason="license"` and no carrier request is made. |

Continuations are deliberately **not** re-evaluated for licensing: a later turn
on an admitted session, a browser reconnect through a new one-use ticket, a
worker replacement, or a carrier status callback all continue the existing
session. Expiry therefore stops new sessions and dials while active calls finish
normally.

Every continuation is still bounded by an **absolute session deadline** persisted
at admission (`runtime_sessions.session_deadline_at`, `ONEONE_RUNTIME_SESSION_MAX_SECONDS`,
default 900 s). The same bound is enforced in the shared turn path
(`process_message`), the authenticated and public message endpoints, connection-ticket
issuance, socket admission and voice workers; reconnects keep the original deadline.
Legacy rows without the column derive the same bound from `created_at`. A session
admitted while licensed may cross entitlement expiry but cannot run past its
supported lifetime: an eight-day-old session is rejected even if its pass
expired only recently.

Persisted admission identity:

* `runtime_sessions.admission_entitlement_id`, `admission_expires_at`,
  `admission_checked_at` and `session_deadline_at` record the entitlement that
  admitted the session and its absolute lifetime bound.
* `calls.admission_entitlement_id`, `admission_expires_at` and
  `admission_checked_at` record the entitlement rechecked immediately before
  every admitted outbound dial (individual and campaign) and the entitlement
  evaluated for each admitted inbound call.
* Nothing stores the signed entitlement blob; entitlement signatures and clock
  observation remain in the licensing tables.

Carrier media (Twilio Media Streams):

* The admitted runtime conversation is created once, at call setup — for inbound
  calls inside `create_inbound_call` (only when routing succeeds) and for
  individual outbound Twilio calls inside `_dial` before the carrier request. The
  call stores `runtime_session_id` and `conversation_id`.
* Media authorization (`backend/app/carrier_media.py`) validates the short-lived,
  single-use stream token and every stored binding, then checks that the runtime
  session is still `active` and within its original absolute deadline. It never
  calls `start_session`, never re-evaluates entitlement and never resets the
  deadline. A call admitted while licensed therefore connects its media after
  entitlement expiry and continues for its original authorized lifetime.
* Legacy or unsupported sessions without persisted `admission_checked_at` evidence
  are rejected at media connect unless `ONEONE_LICENSE_DEV_MODE=true`. A media
  connection can never create a new unlicensed session.
* A definitively rejected outbound dial ends its admitted session; an ambiguous
  dial keeps it for a possible late media connection and is never redialed.
* Carrier sessions share the same workspace cap (default 2), installation ceiling
  (default 10) and absolute deadline as browser sessions. Media admission reuses
  the worker registry/ownership path, so browser and carrier capacity are
  accounted together.

Campaigns:

* A denied dispatch pauses the campaign (`status="paused"`,
  `pause_reason="license"`, `paused_at`) and blocks queued work.
* Renewal does **not** resume campaigns. `POST /campaigns/{id}/resume` (or a
  `PATCH` to `running`) is an explicit authorized action that requires admission,
  then clears the pause reason. Consent, DNC, destination, calling-window,
  capacity and license are rechecked again at dispatch.
* Durable campaign workers recheck admission immediately before every dial. The
  first denial pauses the campaign with `pause_reason="license"` and blocks
  pending jobs; ambiguous in-flight calls keep their admitted session for a
  possible late media connection and are never redialed automatically.

API error body:
`{"detail": "...", "code": "license_expired", "reason": "expired", "retryable": true}`.
Stable admission codes are `license_missing`, `license_expired`,
`license_clock_anomaly`, `license_not_yet_valid`,
`license_installation_mismatch`, `license_release_ineligible`,
`license_unverifiable`, and `license_invalid`.

Management surfaces stay available after expiry: authentication, agents,
knowledge, conversations, call records/recordings, exports, settings, status,
activation, renewal and administrator recovery are not gated. The status
endpoint reports `admission_allowed`, `admission_reason` and
`admission_message`; `/api/v1/runtime/status` reports `license_admitted`,
`license_reason` and `license_message`. The diagnostics command adds a
read-only `LICENSE-001` check with the same non-secret fields.

Customer cloud/provider charges can continue after OneOne access expires:
provider accounts, carrier numbers, telephony minutes, model tokens and storage
are billed by those vendors independently of the OneOne pass. Expiry stops new
OneOne AI sessions and dials; it does not cancel or refund vendor charges.

## Deliberately out of scope

* Checkout, merchant integration, prices, receipts, subscriptions, and refunds.
* Self-serve pass purchase or plan changes.
* Cluster-wide license state (durable campaign workers are implemented and gated
  per dial).
* Hardware binding or tamper-proof clock attestation.
* Serving private keys or the admin API from the customer installation.
