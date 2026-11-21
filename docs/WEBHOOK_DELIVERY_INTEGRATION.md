# Durable webhook delivery integration note

This note is the integration boundary between the durable webhook queue (this
branch, `feature/durable-webhooks`) and the producers/routes/docs owned by the
parallel `feature/developer-api` branch. The existing inline emitter and its
routes are unchanged; this branch adds the persisted queue, worker and recovery
loop and leaves production producers to the follow-up PR.

## At-least-once delivery

Delivery is **at-least-once**, not exactly-once. A delivery the receiver already
accepted can be sent again when the worker loses its acknowledgement, its lease
expires, or a restored installation is replayed. Receivers must deduplicate on
the stable delivery id (`X-OneOne-Delivery`, the `webhook_delivery_jobs.id`). The
event body, creation time and event id are fixed at enqueue time, so every retry
is byte-identical.

## Enqueue contract

```python
def enqueue_event(
    session: Session,            # the caller's workspace-scoped transaction
    *,
    event_id: str,               # stable event id, e.g. "evt_..."
    event: str,                  # bounded event type, e.g. "conversation.ended"
    data: dict[str, Any],        # approved payload fields only
    now: datetime | None = None,
) -> EnqueueResult
```

* Snapshots the workspace's **active** subscriptions whose `events` contain the
  event type or `"*"`.
* Enforces **one delivery per workspace, event and endpoint** with a unique
  constraint; a duplicate enqueue returns the existing delivery ref.
* **Never commits.** The producer owns the commit.
* Bounds the canonical body with `ONEONE_WEBHOOK_DELIVERY_MAX_PAYLOAD_BYTES` and
  rejects oversized payloads before writing any row.
* Persists only the approved payload fields. The endpoint signing secret is read
  from `webhook_endpoints` at send time and is never written to the job, an
  attempt row, a log line or an error string.

After the producer commits, publish the best-effort wake-up:

```python
result = enqueue_event(session, event_id=..., event=..., data=...)
session.commit()                              # producer owns the commit
publish_enqueued(result)                      # Redis carries only ids
```

`publish_enqueued` sends only the job id and workspace id to the `webhooks`
Celery queue. If the broker is down, `recover_deliveries` republishes committed
rows whose wake-up was lost.

### Where the call belongs

Call `enqueue_event(**session**)` on the same session and inside the same
business transaction that establishes the lifecycle fact, **before** the
producer commits. If that transaction rolls back, no delivery intent exists. Do
not call it after the commit, and do not open a second session: the
row-lock/unique-constraint dedupe depends on the caller's transaction.

```python
# producer sketch (follow-up PR wires the real producers)
session.add(conversation)                     # business write
enqueue_event(session, event_id=..., event="conversation.ended", data={...})
session.commit()
publish_enqueued(result)
```

## Adapter contract

The worker's send boundary is injectable so tests and the Linux smoke fixture
use a local deterministic receiver:

```python
def adapter(request: DeliveryRequest) -> DeliveryOutcome

@dataclass(frozen=True)
class DeliveryRequest:
    delivery_id: str          # stable, == webhook_delivery_jobs.id
    event_id: str             # stable event id
    event: str
    body: str                 # canonical original body, identical on retries
    url: str
    secret: str               # endpoint signing secret, in memory only
    timeout_seconds: float

@dataclass(frozen=True)
class DeliveryOutcome:
    success: bool
    status_code: int | None
    category: str             # bounded identifier, safe for logs
    retryable: bool
    latency_ms: float
```

The default adapter is `app.webhook_delivery.deliver_http`. It signs with the
shared `app.webhooks.sign_payload` helper, sends with redirects disabled and a
bounded timeout, and returns a bounded category. It **never** returns the raw
response body.

Retryable: connection errors, timeouts, `408`, `429`, `5xx`, and an adapter
crash. Terminal: `2xx` (success), other `4xx`, an invalid/private URL, a missing,
paused, or cross-workspace endpoint, and attempts exhausted. A terminal outcome
is never retried automatically.

## Worker and recovery scheduling

* Worker: `celery -A app.celery_app:celery_app worker --queues=webhooks`
  (`oneone.webhook.process_delivery`). It claims with a conditional update,
  holds an expiring lease, rechecks the endpoint immediately before sending, and
  finalizes only under its claim token. A late finalize from a recovered lease
  is discarded as `stale`.
* Recovery: `python -m app.webhook_recovery --loop` requeues expired leases,
  republishes committed queued rows whose wake-up was lost, and never touches
  `blocked` rows. Compose runs it as `webhook-recovery` with a heartbeat file.
* Attempt history is persisted in `webhook_delivery_attempts`
  (`running → retried/succeeded/failed/abandoned`).
* Backup preflight counts queued/running deliveries as active writers; restore
  quarantine parks them as `blocked` with `pause_reason = restore_review` so
  delivery resumes only after explicit operator review.

## Signed header mapping

The existing inline emitter sets `X-OneOne-Delivery` to per-attempt random
`event_id` and uses the same value as the envelope `id`. The durable queue
separates the two:

| Header | Durable value | Meaning |
| --- | --- | --- |
| `X-OneOne-Delivery` | `webhook_delivery_jobs.id` | **stable delivery id**, preserved across retries; receivers deduplicate on this |
| `X-OneOne-Event` | `event` | event type |
| `X-OneOne-Event-Id` | `event_id` | stable event id (the envelope `id`) |
| `X-OneOne-Signature` | `t=<ts>,v1=<hmac>` | HMAC-SHA256 over `<ts>.<body>` with the endpoint secret |

Both the inline emitter and the durable worker use `app.webhooks.sign_payload`,
so the signature algorithm is identical. The follow-up PR should make the inline
emitter emit `X-OneOne-Delivery` as the stable id and document the new header in
the public webhook guide.

## Migration ancestry

This branch adds revision `f6c3a9d2e4b7` (`durable webhooks`) with
`down_revision = "d4a8c2e6f1b9"`, the current `origin/main` head.

The scoped-key PR (`feature/developer-api`) must **not** branch a second head
from `d4a8c2e6f1b9`. Before merge, order the two migrations into a single chain:
either set the scoped-key revision's `down_revision` to `f6c3a9d2e4b7`, or rebase
this migration onto the scoped-key revision. The combined customer schema must
have exactly one Alembic head.

## Follow-up PR

* Wire the real lifecycle producers to `enqueue_event` + `publish_enqueued`
  inside their business transactions.
* Retire the inline `deliver_event`/`emit_event` path once parity is confirmed.
* Update the public webhook guide: at-least-once semantics, dedupe on
  `X-OneOne-Delivery`, `X-OneOne-Event-Id`, and retry/terminal behavior.
* Reconcile the Alembic ancestry above.
