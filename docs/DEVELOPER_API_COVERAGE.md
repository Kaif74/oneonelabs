# Developer API coverage inventory

This inventory tracks which OneOne capabilities are exposed to scoped developer
keys, which are planned, and which are intentionally limited to interactive
sessions. It exists so the [Developer API reference](./DEVELOPER_API.md) never
promises access the backend does not enforce.

Legend:

- **available** — implemented and enforced by a scope today.
- **planned** — not yet exposed; no scope is enforced, so scoped keys are denied.
- **interactive-only** — must be driven from the browser console; refused for
  every API key, scoped or legacy.

| Area | Status | Scope(s) / routes | Notes |
| --- | --- | --- | --- |
| Agents, drafts, versions | available | `agents:read`, `agents:write` | List/read/create/edit/duplicate, versions, restore. |
| Agent workflow | available | `workflow:read`, `workflow:write` | Read and replace the typed v2 graph; validator reused. |
| Procedures | available | `procedures:read`, `procedures:write` | CRUD. |
| Guardrails | available | `guardrails:read`, `guardrails:write` | CRUD. |
| Tools and attachments | available | `tools:read`, `tools:write` | CRUD plus `PUT /tools/{id}/agents` attachment. |
| Provider connection bindings | available | `connections:read`, `connections:write` | Read connections/events and bind existing ones. Credentials are never returned or accepted. |
| Provider connection credentials | interactive-only | — | `POST /provider-connections`, rotate, test, revoke are unclassified and denied to scoped keys. |
| Scripted tests | available | `tests:read`, `tests:write`, `tests:run` | Create/edit and execute against draft or published target with fixtures. |
| Publishing releases | available | `agents:publish` | Reuses `capture_config`/`AgentRelease`; immutable releases. |
| Webhook subscriptions | available | `webhooks:read`, `webhooks:write` | Event discovery, subscribe, test delivery, delivery history. |
| Webhook signing secrets | interactive-only | — | Read/rotate require a session. |
| Knowledge and indexing | planned | — | No scope enforced; documents, jobs, search, and index build/activate return 403 for scoped keys. |
| Provider and number configuration | interactive-only | — | Carrier accounts, phone numbers, and BYOK credentials stay in the console. |
| Campaigns and dispatch | planned | — | Campaign CRUD and dispatch are unclassified; denied to scoped keys. |
| Live calls and dialing | interactive-only | — | Telephony call control, transfers, and runtime sessions are excluded. |
| Recordings, exports | interactive-only | — | Recording media/download/export and data export/purge require a session. |
| Analytics | planned | — | No read scope yet; denied to scoped keys. |
| Durable webhook delivery | planned | — | Delivery is synchronous with bounded retries today; a queue is planned. |
| Legacy role keys | available (legacy) | role-based | Continue to work on existing workspace resource routes, subject to the interactive-only guard. |

## Next-phase candidates

1. Knowledge and indexing: add `knowledge:read`/`knowledge:write` with job
   polling once indexing exposes a durable job resource.
2. Analytics read: add `analytics:read` with date-range filters.
3. Durable webhook delivery: move delivery onto the existing queue infrastructure
   and add replay plus a delivery-attempt resource.
4. Campaigns: expose read and a guarded dispatch scope only after campaign
   consent and do-not-call checks are proven at dispatch time.
5. Provider configuration: expose a read-only connection inventory before any
   credential write path.
