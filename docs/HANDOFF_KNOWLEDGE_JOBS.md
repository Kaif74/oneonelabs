# Build handoff: durable knowledge ingestion

Start from `main` at `317d03e` or a later agreed baseline. Work on
`codex/knowledge-ingestion`. Commit small, reviewable changes and push the branch to
GitHub. Leave merging until review. No paid services or infrastructure purchases.

## Outcome

Move document extraction, URL fetching, chunking and indexing out of API request
handlers into durable background jobs. A user submits work, sees its status, and
receives a usable document after successful completion. A worker restart must not
lose accepted work or create duplicate chunks.

This is the first bounded slice of Milestone 2's knowledge work. Versioned shared
indexes and CPU multilingual-e5-base are a subsequent slice: prepare for them, but
do not claim them implemented by introducing jobs alone.

## Current code and constraints

- `backend/app/api/routes/knowledge.py` currently calls extraction/fetching and
  `reindex_document` in the request path.
- `backend/app/knowledge.py` owns chunking, Unicode-aware lexical retrieval and
  indexing. `backend/app/ingestion.py` owns extraction and URL fetching;
  `backend/app/embeddings.py` owns optional external embeddings.
- `KnowledgeDocument` and `KnowledgeChunk` live in `backend/app/models.py`.
- Published releases and runtime sessions already freeze knowledge chunks/vectors
  in `backend/app/publication.py`. Preserve this behavior: draft reindexing or
  deletion must not change an existing release or session.
- Use the existing `TenantSession` for worker database operations. An arbitrary
  workspace ID supplied in a queue message is not proof of resource ownership.
- Redis exists; no Celery worker module or Celery dependency exists at this baseline.
  Read the repository instructions and relevant installed Next.js guides before
  frontend changes. Do not overwrite unrelated work.

## Required behavior

1. Add a persisted job model and migration, with globally unique ID, workspace,
   document, operation, status, attempts, timestamps, bounded retry policy and a
   safe user-facing error. Track document revision/generation so stale work cannot
   overwrite a later edit, deletion or reindex request.
2. Use Celery workers and Redis for execution, with a database job/outbox record
   as the durable source of accepted work. Handle the database-commit/queue-publish
   gap; document how pending work is recovered. Broker delivery can repeat.
3. Make task claims and document finalization atomic and idempotent. Recover
   abandoned work after worker loss; concurrent or delayed tasks must not duplicate
   chunks or publish stale results. Bound retries and distinguish permanent input
   errors from transient failures.
4. Preserve a usable prior index while reindexing. Install replacement chunks and
   document counts/status together only after indexing succeeds. Clean up temporary
   results on failure; reject embedding dimension mismatches.
5. Provide typed, workspace-scoped job-status APIs and return a job reference for
   asynchronous submissions. Keep document-list/detail behavior useful. Update the
   Knowledge UI to show queued/running/failed/completed states and an explicit retry
   action. Update API clients for any changed response contracts.
6. Persist uploaded source material before acknowledging acceptance. Use private
   filesystem storage for this local slice behind a storage interface; do not put
   raw uploaded content in Redis messages or expose arbitrary server paths. Document
   retention and cleanup for completed, failed and deleted jobs/documents.
7. Run URL fetches under existing endpoint protections and resource limits in the
   worker too. Never log credentials or raw customer documents. External embeddings
   must use the configured provider explicitly; no silent provider substitution.
8. Add the worker/recovery process to development Compose and document startup,
   stopping, recovery and migration procedures. Keep management endpoints private.

## Verification required for review

- Submission returns promptly while indexing is blocked by a deterministic adapter.
- Accepted work survives API/worker restart and broker publication failure.
- Repeated delivery and concurrent workers produce one effective index update.
- Worker loss, bounded retries, provider failure and malformed documents yield
  recoverable, accurate job/document states.
- Edit/delete/reindex races reject stale completion; a failed rebuild preserves the
  previous usable index. Published releases and existing sessions retain their copy.
- Cross-workspace API access, job execution and storage access are rejected, including
  a queue message pairing one workspace with another workspace's document/job.
- English/Hindi text retrieves correctly; dimension mismatches fail explicitly.
- Existing backend tests, relevant new regressions, restricted-role PostgreSQL
  tests, migration upgrade/downgrade/upgrade, frontend types/build and lint pass.

Use deterministic adapters for verification; do not spend provider credit. Mocks do
not establish production worker capacity, speech quality or AWS certification.

## Review handback

Return the GitHub branch/PR link and commit hashes, migration instructions, exact
verification commands/results, API contract changes, recovery design and known
limitations. Include any unresolved decisions or failing checks. Do not mark the
whole execution milestone complete.

Coordinate changes to publication/runtime, the shared evaluation engine or license
admission before editing those areas. Carrier/campaign work, installation/licensing,
embedding-model downloads and a shared versioned-index redesign are outside this slice.
