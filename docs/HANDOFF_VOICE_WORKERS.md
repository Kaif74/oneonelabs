# Build handoff for separate voice workers

Implement this Milestone 2 slice after the validated-workflow PR has completed review and
its final changes are available on `main`. Fetch that baseline and create
`feature/voice-workers`. Record the actual base commit in the review handback. Commit and
push coherent checkpoints as the implementation progresses.

## Expected outcome

Browser voice sessions run in dedicated, long-running CPU worker processes. The API
authenticates the browser, admits the session and relays its audio/control stream to the
assigned worker. The worker owns speech-provider connections, voice-turn execution,
interruption and cleanup. Preview continues to use the published/draft configuration and
validated workflow behavior already implemented in the shared runtime.

A technical reviewer must be able to start two worker processes locally, complete a
deterministic voice conversation through the normal browser-facing endpoint, verify
capacity/ownership enforcement and observe predictable cleanup after a worker dies.

## Current implementation to inspect

- `backend/app/api/routes/runtime.py` owns session/message APIs, ticket issuance and
  `/api/v1/runtime/sessions/{id}/audio`. Its `_stream_audio` currently starts speech
  processing inside the API process.
- `backend/app/deepgram_audio.py` implements the BYOK Nova-3/Flux PCM transport. It owns
  provider WebSockets, streaming synthesis, bounded queues, interruption and session
  finalization. `speech_config` resolves pinned provider references and decrypts keys.
- `backend/app/audio_pipeline.py` contains the optional local Pipecat pipeline. The
  customer BYOK transport currently has a separate implementation. Inspect the installed
  Pipecat version and public APIs before choosing the worker pipeline integration.
- `backend/app/runtime_stream.py::turn_events` bridges incremental output to
  `backend/app/runtime.py::process_message`. That shared engine owns tools, retrieval,
  guardrails, workflow transitions and persisted results.
- `backend/app/session_access.py` checks cookie/bearer authentication, origin, role,
  workspace and a short-lived single-use transport-bound ticket before accepting sockets.
  Browser tickets travel in WebSocket subprotocols.
- `backend/app/limits.py` supplies Redis-backed socket leases and per-session turn locks.
  A socket lease currently has a fixed 930-second TTL. Inspect lock/timeout behavior when
  designing worker heartbeats and ownership expiry.
- `src/lib/runtime-client.ts` and the voice-preview UI consume the existing event/PCM
  protocol. Caddy and the Next proxy provide same-origin routing.
- `docker-compose.yml` already has private PostgreSQL/Redis and separate knowledge Celery
  workers. Voice sessions need live streaming transport and long-lived ownership. Celery
  remains available for background jobs.
- Existing coverage includes `backend/tests/test_byok.py` speech/ticket/publication
  regressions, `test_shared_limits.py` and the shared workflow/runtime/evaluation tests.

Read `AGENTS.md` and relevant installed Next.js guides before frontend edits. Re-read the
merged workflow implementation and tests because its reviewed interfaces may differ from
the branch inspected when this handoff was written.

## Implementation scope

1. Add an independently started voice-worker service with a bounded number of active
   sessions per process. Move BYOK STT/TTS connections and voice-triggered execution of
   the shared engine into that service. Build toward the planned Pipecat worker pool
   through supported APIs and preserve incremental output and interruption behavior.
   Document the pipeline/package choice and any remaining integration work accurately.
2. Keep browser audio admission at the existing same-origin API endpoint. A private
   authenticated WebSocket between gateway and worker is the suggested transport for
   PCM/control frames and events. Define typed, versioned internal messages. Preserve
   the browser protocol or provide a compatible client update through its normal entry
   points. Bound frame size, queues, idle time and send/receive deadlines on both hops.
3. Authenticate the internal service connection and authorize each session assignment.
   Use a short-lived assignment proof bound to workspace, runtime session, worker and
   ownership generation. Reject replay, expired grants, mismatched assignments and
   attempts to select arbitrary sessions/workspaces. Derive authority from authenticated
   admission and persisted ownership. Recheck resource ownership with `TenantSession`.
4. Workers resolve provider credentials by reference from the pinned session configuration.
   Provider keys remain within trusted server processes. Internal dispatch, logs and
   browser events carry the identifiers and control data needed for execution. Preserve
   provider endpoint protections, explicit credential rotation/revocation and redacted
   failure responses.
5. Implement atomic worker assignment and shared capacity accounting in Redis, with
   renewable ownership leases/heartbeats and compare-and-release cleanup. Enforce one
   owner per voice session across gateway and worker replicas. Guard turn finalization
   and late output with ownership checks so an expired/replaced worker cannot commit
   stale workflow/transcript state or continue bot playback.
6. Make worker, workspace and installation audio-admission limits configurable. The
   product defaults are two concurrent calls per workspace and an installation target
   of ten. Clamp admission to available worker capacity and reject excess sessions with
   a clear result. Prove atomic admission/release under concurrent requests. Report the
   actual locally exercised capacity and resource use separately from the target.
7. Propagate interruption/cancellation promptly across the gateway and worker. Cancel
   pending speech and model work, discard stale-generation audio/deltas and preserve
   the shared engine's finalization rules. Keep guardrail buffering, workflow transitions,
   tool evidence and pinned releases consistent with text/evaluation execution.
8. Handle browser disconnect, explicit end, provider failure, worker death, gateway loss,
   lease expiry and Redis/database outages. Choose and document a deterministic failure
   policy. Ending an affected session and requiring a fresh preview is acceptable for
   this slice. Preserve committed results, release capacity safely and record a useful
   diagnostic reason. A failed voice transport must not automatically replay business
   tool calls whose effects may already have happened.
9. Support graceful draining. A draining worker stops admitting sessions, lets active
   work finish within a configured deadline, then cancels/finalizes remaining sessions.
   Health/readiness and capacity endpoints remain private and describe dependency and
   admission readiness. Add the worker to Compose with a suitable command, dependency
   configuration, secrets, shutdown settings and health checks.
10. Provide a reproducible multi-process/container verification harness with deterministic
    speech/LLM/tool adapters. Exercise the normal gateway endpoint and actual worker
    transport, including kill/restart behavior. Keep local-audio development mode and
    agents without audio functional, or document an explicit compatible migration.

Keep raw PCM on the streaming transport with bounded buffering. Redis can coordinate
ownership/capacity and control messages. Durable session results belong in PostgreSQL.
The knowledge job queue's dispatch/retention semantics differ from voice streaming.

## Acceptance checks for review

- A ticket-authenticated PCM conversation through the normal API endpoint performs
  retrieval and tool execution, follows the merged workflow, streams a spoken reply,
  handles interruption and persists its transcript/workflow evidence from a worker PID.
- Two real worker processes receive assignments. Concurrent admission at capacity never
  overbooks a worker/workspace/installation, and a second socket cannot own the session.
- A slow consumer and sustained input reach bounded backpressure/timeout behavior.
  Gateway/worker loss and provider errors release resources without growing queues.
- Worker death during a turn leaves a diagnosable session and preserves committed data.
  Lost ownership prevents late completion/output. Recovery does not repeat tool effects.
  Capacity becomes available again after cleanup or bounded lease expiry.
- Replayed/expired/mismatched worker grants and cross-workspace resource combinations are
  rejected. Revoked/disabled providers fail explicitly. Secrets do not appear in events,
  logs or the browser bundle. Use the restricted application database role.
- An edit/republication during a session preserves its pinned prompt, provider references,
  knowledge and workflow. Existing workflow compatibility tests continue to pass.
- Graceful drain refuses new assignments and finishes or times out active sessions with
  a clear outcome. API text requests remain responsive during active worker speech.
- Existing backend tests and focused new regressions pass, together with lint, frontend
  types/build, Docker image build and Compose configuration. For schema changes, verify
  upgrade/downgrade/upgrade on disposable PostgreSQL and SQLite databases.
- Record measured test concurrency, CPU/memory, cleanup time and interruption propagation.
  Real English/Hindi quality and end-of-speech latency qualification use a later bounded
  provider test run. Use deterministic adapters and local infrastructure for this slice.

## Review handback

Return the GitHub branch/PR and commit hashes, actual base commit, process/transport
architecture, assignment/authentication and ownership rules, failure/drain policy, schema
or protocol changes, startup commands and exact verification results. Identify any
unverified behavior or remaining work. Update capability/status/operator documentation
for what was implemented. Continue without purchasing infrastructure or subscriptions.

Subsequent work includes shared versioned knowledge indexes, CPU multilingual-e5-base,
real speech/load qualification, Twilio/Exotel calling, campaigns, installation and
licensing. The current handoff centers on the browser BYOK worker boundary and lifecycle.
