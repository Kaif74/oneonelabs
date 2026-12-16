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
| Provider connection credentials | restricted | — | `POST /provider-connections/verify-and-connect` requires an interactive administrator and denies all API keys. Legacy create, rotate, test and revoke remain unclassified and denied to scoped keys. |
| Scripted tests | available | `tests:read`, `tests:write`, `tests:run` | Create/edit and execute against draft or published target with fixtures. |
| Publishing releases | available | `agents:publish` | Reuses `capture_config`/`AgentRelease`; immutable releases. |
| Webhook subscriptions and delivery | available | `webhooks:read`, `webhooks:write` | Event discovery, subscriptions, durable tests and lifecycle history, attempts, and replay. |
| Webhook signing secrets | interactive-only | — | Read/rotate require a session. |
| Knowledge and indexing | available | `knowledge:read`, `knowledge:write` | Submit documents, attach agents, search, poll jobs, build or activate indexes. |
| Provider and number configuration | interactive-only | — | Carrier accounts, phone numbers, and BYOK credentials stay in the console. |
| Campaigns and dispatch | available | `campaigns:read`, `campaigns:write`, `campaigns:dispatch` | Inspect campaigns, configure campaigns and contacts, and explicitly run or resume dispatch. |
| Live calls and dialing | interactive-only | — | Telephony call control, transfers, and runtime sessions are excluded. |
| Recordings, exports | interactive-only | — | Recording media/download/export and data export/purge require a session. |
| Analytics | available | `analytics:read` | Workspace and agent aggregates with a 1–90 day lookback. |
| Legacy role keys | available (legacy) | role-based | Continue to work on existing workspace resource routes, subject to the interactive-only guard. |

## Next-phase candidates

See the [implementation plan](./IMPLEMENTATION_STATUS.md#developer-api-webhooks-and-documentation)
for the acceptance checklist.
