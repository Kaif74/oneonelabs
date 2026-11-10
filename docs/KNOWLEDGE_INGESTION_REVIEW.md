# Knowledge ingestion implementation review

Reviewed the uncommitted implementation on `codex/knowledge-ingestion`, based on
`5d309e0`. The agent implemented the core handoff: persisted jobs/revisions, Celery
dispatch and recovery, private source storage, atomic index replacement, asynchronous
workspace APIs, UI progress/retry controls, migration, configuration and component tests.

## Findings fixed before commit

- **Worker startup:** the Celery application did not import its task module. Added explicit
  task inclusion and a fresh-process registration regression; a real Linux worker now
  consumes the task successfully.
- **Concurrent edits and recovery:** document revision increments were not serialized and
  recovery could overwrite a newer claim. Mutations now lock and refresh document/job
  rows in a consistent order. Restricted-role PostgreSQL tests exercise simultaneous
  claims and edits. Stale failures cannot mark a newer revision failed.
- **Pending edit reversal:** saving the currently installed text while another edit was
  queued did not supersede that queued edit. It now creates a newer revision/job.
- **Source retention:** old failed jobs could delete a source used by an active retry.
  Cleanup now checks shared references under the document lock. Storage failures retain
  references for retry, including document deletion. Workspace knowledge purge now removes
  jobs/uploads as well as chunks/documents.
- **Failure and resource handling:** empty indexing input now fails permanently; workers
  have lease-related task time limits; storage rejects resolved paths escaping a workspace.
  Worker containers no longer inherit the API-only HTTP health check.
- **UI recovery:** polling continues after a transient refresh failure without overlapping
  requests. Updated capability claims and regenerated dependency inventory/notices for Celery.

## Verification

- Full backend suite: **208 passed**, no failures or skips; local PostgreSQL/Redis enabled.
- Final knowledge-focused regression run: **34 passed**, including the subsequently added
  pending-edit reversal regression.
- Linux container smoke: queued private upload, Hindi text indexing, duplicate delivery,
  killing a worker during a controlled local fetch, lease recovery and restart completion.
  The restarted job used a second attempt; the duplicated completed job remained at one.
- Migration `b9d4f6a7c8e1`: upgrade/downgrade/upgrade on PostgreSQL and SQLite.
- Frontend type check/production build, Python lint, Docker backend image build, Compose
  configuration and diff whitespace checks passed. One existing Starlette TestClient
  deprecation warning remains.

Commands and test setup are recorded in `VERIFICATION.md`. No paid provider or cloud
resources were used. This is an implementation checkpoint, not production certification.

## Remaining limits

Shared versioned indexes and CPU multilingual-e5-base were explicitly deferred from this
handoff slice. Published/session knowledge copies remain unchanged. Browser visual checks,
production capacity/resource sizing and a full-stack installation exercise remain pending.
Retention is an explicit maintenance command. A crash between writing an upload and
committing its job can leave an unreferenced file; automatic orphan-file reconciliation
remains to be built. Existing legacy endpoint/provider qualification gates still apply.
