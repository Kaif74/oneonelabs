# OneOne Labs Developer API

The Developer API is the supported subset of the OneOne HTTP API for scoped API
keys. It lets a coding agent create a draft agent, edit its workflow, run a
scripted test, and publish a release when the key is authorized.

The same reference is available inside the installed app at **`/developers`**
(linked from the global Docs button and Settings → Developers → Developer API),
and in machine-readable form at:

- [`/api/v1/openapi.json`](../backend/app/api/routes/developers.py) — generated
  from the installed routes; each operation lists its required scope and
  internal worker, carrier-callback, and public routes are omitted.
- `/llms.txt` — a short discovery file for coding agents.

> Authenticate every request with `Authorization: Bearer oneone_sk_…`. All routes
> are under `/api/v1`.

## Create a key

An administrator opens **Settings → Developers → API keys** and creates a key.
The default **Agent Builder** preset lasts seven days and covers drafting. The
secret is shown once; store it in the coding agent's secret store as
`ONEONE_API_KEY` and set `ONEONE_BASE_URL` to the installation URL.

## First request

List agents with the key you just created:

```bash
export ONEONE_BASE_URL="http://localhost:8000"
export ONEONE_API_KEY="oneone_sk_..."

curl -sS "$ONEONE_BASE_URL/api/v1/agents?limit=5" \
  -H "Authorization: Bearer $ONEONE_API_KEY"
```

## Tested recipe

Create a draft, save and read back a branching workflow, run a scripted test
with a tool fixture, then publish. The scopes used are named after each step.

```bash
BASE="$ONEONE_BASE_URL/api/v1"
auth=(-H "Authorization: Bearer $ONEONE_API_KEY" -H "Content-Type: application/json")

# 1. Create a draft agent (agents:write)
AGENT_ID=$(curl -sS "${auth[@]}" -X POST "$BASE/agents" \
  -d '{"name":"Release Agent","description":"created by a coding agent"}' \
  | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')

# 2. Save a branching workflow (workflow:write)
curl -sS "${auth[@]}" -X PUT "$BASE/agents/$AGENT_ID/workflow" -d '{
  "schema_version": 2,
  "nodes": [
    {"id":"start","kind":"trigger","title":"Start","config":{}},
    {"id":"decide","kind":"logic","title":"Intent","config":{"condition":"book or question"}},
    {"id":"book","kind":"agent","title":"Book","config":{"instructions":"Book the room."}},
    {"id":"answer","kind":"agent","title":"Answer","config":{"instructions":"Answer the question."}},
    {"id":"end","kind":"end","title":"End","config":{}}
  ],
  "edges": [
    {"id":"e1","from":"start","to":"decide"},
    {"id":"e2","from":"decide","to":"book","priority":2},
    {"id":"e3","from":"decide","to":"answer","priority":1},
    {"id":"e4","from":"book","to":"end"},
    {"id":"e5","from":"answer","to":"end"}
  ]
}' >/dev/null

# 3. Read it back (workflow:read)
curl -sS "${auth[@]}" "$BASE/agents/$AGENT_ID/workflow"

# 4. Create and run a scripted test with a tool fixture (tests:write, tests:run)
curl -sS "${auth[@]}" -X POST "$BASE/tests" -d "{
  \"id\": \"test_release\",
  \"agent_id\": \"$AGENT_ID\",
  \"name\": \"Greeting\",
  \"scenario\": [\"Hello there\"],
  \"success_criteria\": [\"help\"],
  \"tool_fixtures\": {\"lookup_reservation\": {\"status\":\"success\",\"result\":{\"found\":true}}}
}"
curl -sS "${auth[@]}" -X POST "$BASE/tests/test_release/run" -d '{"target":"draft"}'

# 5. Publish when authorized (agents:publish)
curl -sS "${auth[@]}" -X POST "$BASE/agents/$AGENT_ID/publish" -d '{"label":"v1"}'
```

This sequence is exercised by
[`backend/tests/test_developer_api.py`](../backend/tests/test_developer_api.py).

## Coding-agent prompt

```text
You are working against the OneOne Labs Developer API.

- Base URL: $ONEONE_BASE_URL (all routes are under /api/v1)
- Auth: send "Authorization: Bearer $ONEONE_API_KEY" on every request
- Reference: read $ONEONE_BASE_URL/llms.txt and $ONEONE_BASE_URL/api/v1/openapi.json
- Every operation requires a named scope; a 403 names the missing scope.
- Do not call operations that are not in the reference. Never print the key.

Task: create a draft agent, replace its workflow with a branching graph,
run the scripted tests, and publish only if the key holds agents:publish.
```

## Python example

```python
import os
import requests

BASE = os.environ["ONEONE_BASE_URL"].rstrip("/")
HEADERS = {"Authorization": f"Bearer {os.environ['ONEONE_API_KEY']}"}

agent = requests.post(
    f"{BASE}/api/v1/agents",
    headers=HEADERS,
    json={"name": "Python Agent", "description": "from the docs"},
    timeout=15,
)
agent.raise_for_status()
print(agent.json()["id"])
```

## Scopes

Scoped keys are **default-deny**: an operation must be classified and the key
must hold its scope. Key management, workspace switching, account changes, team
administration, installation licensing, and webhook signing secrets always
require an interactive session, for both scoped and legacy role-based keys.

| Scope | Grants |
| --- | --- |
| `agents:read` | List and read agents, versions, and releases. |
| `agents:write` | Create and edit agent drafts, duplicate agents, record versions. |
| `agents:publish` | Publish a frozen agent release. |
| `workflow:read` | Read an agent workflow graph. |
| `workflow:write` | Replace an agent workflow graph. |
| `procedures:read` / `procedures:write` | Read / manage agent procedures. |
| `guardrails:read` / `guardrails:write` | Read / manage agent guardrails. |
| `tools:read` / `tools:write` | Read / manage tools and attachments. |
| `connections:read` / `connections:write` | Read connections and bind existing ones to an agent. |
| `tests:read` / `tests:write` / `tests:run` | Read / manage / execute scripted tests. |
| `webhooks:read` / `webhooks:write` | Read / manage webhook subscriptions and deliveries. |

Presets: **Agent Builder** (default, seven days) bundles the drafting scopes and
excludes `agents:publish`, `tests:run`, tests, and webhooks; **Agent Builder +
Release** adds scripted tests and publishing. Custom keys may select any scopes.

Provider credentials, live dialing, campaign dispatch, and destructive
operations are never granted to scoped keys.

## Webhooks

Webhooks cover event discovery, subscription setup, test delivery, and delivery
history:

| Operation | Path | Scope |
| --- | --- | --- |
| Event catalog | `GET /api/v1/webhooks/events` | `webhooks:read` |
| List subscriptions | `GET /api/v1/webhooks` | `webhooks:read` |
| Create subscription | `POST /api/v1/webhooks` | `webhooks:write` |
| Update / delete | `PATCH`/`DELETE /api/v1/webhooks/{id}` | `webhooks:write` |
| Test delivery | `POST /api/v1/webhooks/{id}/test` | `webhooks:write` |
| Delivery history | `GET /api/v1/webhooks/{id}/deliveries` | `webhooks:read` |
| Signing secret | `GET`/`POST /api/v1/webhooks/signing-secret[/rotate]` | interactive session only |

Lifecycle events (`conversation.started`, `conversation.ended`,
`tool.succeeded`, `tool.failed`, `channel.created`, `campaign.completed`,
`test.failed`, `contact.created`) are asynchronous notifications. They are
distinct from **HTTP tools** called during a conversation, which are synchronous
request/response calls the agent makes.

Delivery is **synchronous today**. Destinations are validated when a
subscription is written and re-validated at delivery time; redirects are not
followed. A failed delivery is retried up to the subscription's `max_retries`
(0–5) with exponential backoff on `5xx`, `429`, and network errors, then
recorded in the delivery history. A durable delivery queue is planned.

### Receiver example

Verify the signature over the **raw** body, reject stale timestamps, and
deduplicate deliveries:

```python
# receiver.py
import hashlib, hmac, json, os, time

SECRET = os.environ["ONEONE_WEBHOOK_SECRET"].encode()
SEEN: set[str] = set()

def verify_and_handle(raw: bytes, signature_header: str) -> dict:
    parts = dict(part.split("=", 1) for part in signature_header.split(","))
    timestamp, provided = int(parts["t"]), parts["v1"]
    if abs(time.time() - timestamp) > 300:            # reject stale deliveries
        raise ValueError("stale webhook")
    expected = hmac.new(
        SECRET, f"{timestamp}.{raw.decode()}".encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, provided):
        raise ValueError("bad signature")
    envelope = json.loads(raw)
    if envelope["id"] in SEEN:                         # idempotent replay guard
        return envelope
    SEEN.add(envelope["id"])
    return envelope
```

Headers: `X-OneOne-Event`, `X-OneOne-Delivery` (the envelope `id`), and
`X-OneOne-Signature: t=<unix>,v1=<hex-hmac-sha256>` over `"<t>.<raw body>"`.

## Behavior reference

- **Errors.** `401` means the key is missing, expired, or revoked. `403` names
  the missing scope or says the operation is not part of the developer surface.
  `404` means the resource is not in this key's workspace. `422` includes
  field-level validation messages.
- **Pagination.** List endpoints accept `limit` (1–200) and `offset`, and return
  `items`, `total`, `limit`, and `offset`.
- **Idempotency.** Agent and test creates accept a caller-supplied `id`; reusing
  it returns `409`. `PUT …/workflow` is naturally idempotent. There is no
  request-id idempotency key yet.
- **Job polling.** Knowledge indexing and campaign dispatch are asynchronous and
  are not part of the scoped surface yet; when added, callers poll the job
  resource instead of blocking.
- **Provider charges.** Publishing freezes configuration but places no calls.
  Scripted test execution uses the installation or bound provider and can incur
  model cost. Live dialing and campaign dispatch always require the console.
- **Rotation.** Create a replacement with
  `POST /api/v1/auth/api-keys/{id}/rotate`, verify it, then revoke the original
  with `DELETE /api/v1/auth/api-keys/{id}`.

## Coverage inventory

See [DEVELOPER_API_COVERAGE.md](./DEVELOPER_API_COVERAGE.md) for what is
available now, planned next, or intentionally interactive-only.
