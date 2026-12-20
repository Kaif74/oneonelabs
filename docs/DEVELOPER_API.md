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


### Protect read-modify-write workflow edits

`GET /agents/{agent_id}/workflow` returns the current draft `revision`. Include
that value as `expected_revision` in the full-graph `PUT` that you build from
the read. A successful save returns the new revision. If another editor has
saved first, the API returns HTTP 409 with code `workflow_revision_conflict`
and leaves the saved graph unchanged. Fetch the latest graph and reapply your
changes before retrying; do not simply swap in the new revision and resend an
older full graph.

Existing clients may omit `expected_revision` for an unconditional replacement.
Those writes also advance the draft revision. The revision is independent of
the workflow schema version and is not part of a published release.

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
| `knowledge:read` / `knowledge:write` | Search and inspect knowledge, or submit documents and build indexes. |
| `analytics:read` | Read workspace and per-agent aggregates. |
| `campaigns:read` / `campaigns:write` | Inspect campaigns and job progress, or configure campaigns and contacts. |
| `campaigns:dispatch` | Pause, resume, and queue existing campaign work. |

Presets: **Agent Builder** (default, seven days) bundles the drafting scopes and
excludes `agents:publish`, `tests:run`, tests, and webhooks; **Agent Builder +
Release** adds scripted tests and publishing. Custom keys may select any scopes.

Provider credentials, live dialing, campaign dispatch, and destructive
operations are never granted to scoped keys.

## Knowledge, analytics, and campaigns

- **Knowledge.** Upload a document with multipart `POST /api/v1/knowledge/documents/upload`
  (`file`, optional `name`). Poll the returned `job.id` at `GET /api/v1/knowledge/jobs/{job_id}`.
  Set `agent_ids` when adding a text document or patch the uploaded document to attach it.
  Start an index build with `POST /api/v1/knowledge/indexes/build`, poll
  `GET /api/v1/knowledge/indexes/jobs/{job_id}`, then activate the ready version.
  Publish a new release to pick up its pinned configuration.
- **Analytics.** Request `GET /api/v1/analytics/overview?days=30` for workspace aggregates,
  or use the agent and time-series routes in the installed reference. `days` ranges
  from 1 to 90 and defaults to 7.
- **Campaigns.** Use `campaigns:write` to create a draft and configure contacts.
  Obtain the separate `campaigns:dispatch` scope to start with `POST /campaigns/{id}/resume`
  or queue work with `POST /campaigns/{id}/run` under `/api/v1`. Supply a distinct
  `Idempotency-Key` for each run or dial and reuse it for retries of that request.
  Poll `GET /campaigns/{id}/dispatch` with `campaigns:read`. Carrier and provider charges
  may apply. The worker rechecks consent, DNC, destination, calling window, capacity,
  and licensing before dialing.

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
| Delivery status | `GET /api/v1/webhooks/{id}/deliveries/{delivery_id}` | `webhooks:read` |
| Attempt history | `GET /api/v1/webhooks/{id}/deliveries/{delivery_id}/attempts` | `webhooks:read` |
| Replay a failed or blocked delivery | `POST /api/v1/webhooks/{id}/deliveries/{delivery_id}/replay` | `webhooks:write` |
| Signing secret | `GET`/`POST /api/v1/webhooks/signing-secret[/rotate]` | interactive session only |

Lifecycle events include `conversation.started`, `conversation.ended`,
`tool.succeeded`, `tool.failed`, `channel.created`, and `campaign.completed`.
The catalog includes `test.failed` and `contact.created` as reserved events.
Scripted evaluations suppress lifecycle notifications. HTTP tools run during
the conversational turn and return a result to the agent.

Delivery is **at least once**. OneOne records a delivery with the originating
event and sends it from a background worker. The test and replay routes return
`202 Accepted` before sending. Poll the returned delivery ID for its status and
inspect attempts for HTTP status, retry reasons, and latency. History includes
legacy deliveries with numeric IDs and durable deliveries with string IDs.

The worker retries network failures, `408`, `429`, and `5xx` with backoff up
to the subscription and installation limits. Other responses outside `2xx`
end the attempt sequence. Resume a paused endpoint before testing it. To replay
a failed or restore-blocked delivery, send a unique `Idempotency-Key` and reuse
it for retries of that request. Replay keeps the original event, delivery ID,
and body. The receiver may already have accepted that delivery.

The example below queues a test on an active endpoint. Open the response's
`delivery.id` in the status route.

```bash
curl --fail-with-body -sS -X POST \
  "$ONEONE_BASE_URL/api/v1/webhooks/$ONEONE_WEBHOOK_ENDPOINT_ID/test" \
  -H "Authorization: Bearer $ONEONE_API_KEY"
```

### Receiver example

Verify the signature over the raw body and reject stale timestamps. For example,
a `channel.created` envelope contains `id`, `type`, `created` and a `data`
object with the channel ID, kind, name, status and agent ID.

```python
# receiver.py
import hashlib, hmac, json, os, time

SECRET = os.environ["ONEONE_WEBHOOK_SECRET"].encode()

def verify_event(raw: bytes, signature_header: str) -> dict:
    parts = dict(part.split("=", 1) for part in signature_header.split(","))
    timestamp, provided = int(parts["t"]), parts["v1"]
    if abs(time.time() - timestamp) > 300:            # reject stale deliveries
        raise ValueError("stale webhook")
    expected = hmac.new(
        SECRET, str(timestamp).encode("ascii") + b"." + raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, provided):
        raise ValueError("bad signature")
    return json.loads(raw)
```

Use `X-OneOne-Delivery` as a durable deduplication key per receiver subscription,
and verify `X-OneOne-Event-Id` against the signed envelope's `id`. Deduplicate the
signed event ID in that subscription too. Commit the deduplication record and
your side effect together before replying with `2xx`. The signature header is
`X-OneOne-Signature: t=<unix>,v1=<hex-hmac-sha256>`, and retries are signed with
a fresh timestamp.

## Behavior reference

- **Errors.** `401` means the key is missing, expired, or revoked. `403` names
  the missing scope or says the operation is not part of the developer surface.
  `404` means the resource is not in this key's workspace. `422` includes
  field-level validation messages.
- **Pagination.** List endpoints accept `limit` (1–200) and `offset`, and return
  `items`, `total`, `limit`, and `offset`.
- **Idempotency.** Agent and test creates accept a caller-supplied `id`; reusing
  it returns `409`. Reuse `Idempotency-Key` for a retried campaign run, campaign
  dial, or webhook replay.
- **Job polling.** Knowledge indexing, campaign dispatch and webhook delivery
  return acceptance before work completes. Use the installed status routes.
- **Provider charges.** Publishing freezes configuration but places no calls.
  Scripted test execution uses the installation or bound provider and can incur
  model cost. Campaign dispatch requires its own scope and can incur carrier
  charges. Individual live dialing stays in the console.
- **Rotation.** Create a replacement with
  `POST /api/v1/auth/api-keys/{id}/rotate`, verify it, then revoke the original
  with `DELETE /api/v1/auth/api-keys/{id}`.

## Coverage inventory

See [DEVELOPER_API_COVERAGE.md](./DEVELOPER_API_COVERAGE.md) for what is
available now, planned next, or intentionally interactive-only.
