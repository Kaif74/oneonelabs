# Voice latency audit

The release target is p95 below 1,200 ms from the caller finishing speech to the first audible
reply, with reliable barge-in and a complete final reply. The application path is within budget
under the tested workload. Production qualification remains open because the live-provider and
real-playout evidence cannot be produced in this environment.

## What changed

Transport and turn setup:

- Browser capture sends 512 samples at 16 kHz (32 ms, previously 128 ms) and uses an AudioWorklet
  where the browser supports it.
- The Deepgram adapter opens recognition and synthesis sockets concurrently with session loading,
  bounds every provider write, splits large PCM packets for the worker protocol, and forwards model
  deltas to synthesis before the UI.
- Nova-3 endpointing defaults to 300 ms and is configurable through `ONEONE_VOICE_ENDPOINTING_MS`.
- The artificial 12 ms delay per streamed chunk in `AudioPipeline` was removed.

Interruption and final-reply playback:

- Worker output re-checks ownership at the send boundary, so a barge-in or ownership change cannot
  leak stale audio.
- Twilio queues outbound media, so synthesis completion is not playback completion. `audio.completed`
  now places a carrier mark (`oneone.playback.N`) after the final chunk, and the terminal
  `session.ended` waits for that mark to be echoed before closing the media socket
  (`backend/app/carrier_media.py`). A barge-in `clear` releases the pending mark so a hangup does not
  wait on abandoned audio.
- The gateway gives the ordered terminal send the adapter's full drain budget plus a margin, in both
  the ordered sender and the fallback paths (`backend/app/voice_gateway.py`).
- The browser player exposes `drained()` and the preview waits for scheduled audio to finish before
  closing the socket, with a bounded fallback so a suspended `AudioContext` cannot strand the socket
  (`src/lib/audio-client.ts`, `src/components/agents/agent-preview.tsx`).
- Nova interims/finals and Flux turn events now share one caller-speech policy. It treats
  backchannels as acknowledgments (no interrupt, no new turn), rejects short reply echoes by
  transcript overlap, holds unstable interims briefly, holds speech that falls in the reply's
  acoustic tail, and always interrupts on "stop"/"wait". The same decision gates both cancellation
  and turn admission (`backend/app/voice_barge_in.py`, `backend/app/deepgram_audio.py`).
- When a reply is interrupted, the server keeps what the caller actually heard - a phrase-boundary
  prefix derived from the played position, or an elapsed estimate when the client does not
  acknowledge - and passes it to the next turn as context. The next turn is told not to assume the
  undelivered rest was heard and not to repeat an action or booking that already committed
  (`backend/app/voice_barge_in.py`, `backend/app/deepgram_audio.py`, `backend/app/runtime.py`,
  `backend/app/runtime_stream.py`).

Turn admission and browser transport:

- Caller turns pass through one bounded, ordered queue instead of `put_nowait`. Provider finals are
  de-duplicated, a full queue merges the newest speech into the queued turn so no words are lost, and
  admission never blocks the recognition loop (`backend/app/voice_turns.py`,
  `backend/app/deepgram_audio.py`). The queue size is `ONEONE_VOICE_TURN_QUEUE_SIZE`.
- The browser converts queued send bytes to playback time and stops capture once the socket is more
  than 1.5 s behind, offering a fresh connection instead of delivering stale audio. Muted silence
  uses the same send path and the same budget (`src/lib/audio-client.ts`,
  `src/components/agents/agent-preview.tsx`).

Playback identity and correlation:

- Every spoken reply, including the greeting, gets a distinct `playback_id`. The id is attached to
  `audio.started`, `audio.completed` and `audio.interrupted`; the worker ownership `generation` is
  unchanged and continues to fence stale transports (`backend/app/playback.py`,
  `backend/app/deepgram_audio.py`, `backend/app/voice_protocol.py`).
- The browser reports `finished` after the last scheduled source ends and `cleared` when playback is
  stopped early, with the played position. The tracker accepts each id once; duplicate, unknown and
  stale acknowledgments are ignored. Clients that never send an acknowledgment keep the bounded
  terminal drain instead of blocking teardown.
- Twilio mark echoes are associated with the reply id that scheduled them and produce the same
  `finished`/`cleared` acknowledgment for the carrier path (`backend/app/carrier_media.py`).
- Caller turns carry `turn_id` from the final transcript through assistant deltas/completion and the
  audio events, so the benchmark can join capture, transcript, LLM, first TTS PCM and playback.
- The loopback fixture now models aligned caller and assistant tracks for seven scenarios: English
  and Hindi greetings, follow-ups and acknowledgments, an overlapping "wait, stop" barge-in, and a
  repeated request. Echo coupling is calibrated per scenario; the speaker-only check keeps
  assistant-only playback below the caller VAD threshold, and the overlap check keeps caller speech
  above it (`backend/tests/voice_latency_fixture.py`).
- The shared caller-speech policy is unit-tested for stop/wait commands, English and Hindi
  backchannels, reply-echo overlap, stable and stale interims, acoustic-tail holds, and final turn
  admission (`backend/tests/test_voice_barge_in_policy.py`). The existing Nova interim and Flux
  terminal tests run through the same decision path.
- Turn admission is unit-tested for ordering, provider de-duplication, full-queue merging, text-limit
  replacement, blank input and waiting for the next turn (`backend/tests/test_voice_turns.py`).
- The interrupted-reply context is unit-tested for phrase-boundary prefixes, empty prefixes and fully
  delivered replies (`backend/tests/test_voice_barge_in_policy.py`); an integration test confirms the
  note reaches the next turn's runner after a barge-in
  (`backend/tests/test_voice_interim_barge_in.py`).
- Ownership guard throttling and instrumentation are unit-tested for cached input checks,
  always-verified outbound checks, expired leases, lost ownership and stale-generation counts
  (`backend/tests/test_ownership_guard.py`). Queue age is covered in
  `backend/tests/test_voice_turns.py`.

## Evidence

Local, deterministic (mocked providers, in-process runtime, SQLite):

- 20-turn Pipecat loopback through the public audio endpoint, 300 ms simulated endpointing, 20 of 20
  turns completed with no failures, `passed: true`:
  - final transcript p50 303.17 / p95 304.83 / p99 315.56 ms
  - first text p50 373.98 / p95 431.03 / p99 608.12 ms
  - first audible PCM p50 374.48 / p95 436.40 / p99 617.53 ms
- Same fixture after adding per-reply playback ids and turn correlation: 20 of 20 turns completed,
  20/20 final transcripts carried a `turn_id`, and 20 distinct `playback_id` values covered the
  replies (plus the greeting):
  - final transcript p50 306.37 / p95 314.78 / p99 316.96 ms
  - first text p50 384.48 / p95 398.75 / p99 399.58 ms
  - first audible PCM p50 385.39 / p95 400.20 / p99 400.76 ms
- Same 20-turn workload before and after the transport and setup changes (first audible PCM, ms):

  | stage | before p50/p95/p99 | after p50/p95/p99 |
  | --- | --- | --- |
  | final transcript | 302.85 / 306.12 / 307.66 | 303.17 / 304.83 / 315.56 |
  | first text | 377.11 / 498.74 / 626.57 | 373.98 / 431.03 / 608.12 |
  | first audible PCM | 377.78 / 500.25 / 632.58 | 374.48 / 436.40 / 617.53 |

  The tail improved most: first-audible p95 fell about 64 ms and p99 about 15 ms, from removing the
  12 ms per-chunk sleep and starting recognition, synthesis and session loading together. The 300 ms
  Nova-3 endpointing window is the largest single component and stays at its default because no live
  English or Hindi recording is available to justify lowering it.
- Component probe on the in-process runtime: warm turns spend about 18–24 ms in `available_tools`,
  43–48 ms in `generate`, and 7–18 ms in `finalize`. The cold first turn spends about 395 ms in
  `available_tools` and 452 ms in `generate` (import and first-call warmup), which is why the first
  turn dominates p99.

Carrier and worker transport (real gateway and two Linux workers in Docker):

- `scripts/smoke_voice_workers.py` returned exit 0: two-worker assignment and capacity, drain renewal
  beyond the original lease, interruption preventing a cancelled commit, and a worker kill preserving
  data and ending the session were all true. Measured `fixture_conversation_ms` 523 and
  `fixture_interruption_ms` 13.
- Carrier-media unit tests cover the new semantics: playback completion waits for the carrier mark,
  a terminal hangup waits for the final mark before closing, a barge-in `clear` releases a pending
  drain so hangup is immediate, and the drain timeout tracks queued audio.

Browser playout:

- An offline-render harness ran the compiled `PcmPlayer` in headless Edge. Playback was audible,
  `stop()` silenced queued audio, `drained()` waited for playback, `stop()` resolved an outstanding
  drain, and play-after-stop started fresh. All five checks passed.
- The preview exposes a bounded `window.__oneoneVoiceTimeline` with `performance.now()` timestamps
  for call start, microphone start/stop, socket open, audio ready, the first binary frame, audio
  started/completed/interrupted, stop requests and playback acknowledgments. A browser harness can
  therefore measure capture → receive → scheduled output → interruption → stop on one clock
  (`src/lib/voice-timeline.ts`).

Build and static checks:

- The full backend suite completed at 100% with no failures or errors; 787 tests collect on this
  branch, including the new playback tracker, carrier acknowledgment, caller-speech policy, turn
  admission, interrupted-reply context and ownership-guard suites.
- The focused carrier and worker suites pass, with no slow drain hangs (slowest carrier test 3.71 s).
- `npm run typecheck` passed.
- The webpack production build passed (exit 0).
- The Turbopack production build now also passed on this Windows host; the earlier CSS-worker startup
  failure no longer reproduces. The latest run compiles, typechecks and prerenders all 25 routes in
  about 45 seconds.

Known weak point:

- Five local FFmpeg Whisper runs on a short English clip took 1.39–2.59 seconds for transcription
  alone, so the local fallback cannot meet the target on this host.

## Concurrency

The loopback fixture is single-call. The worker smoke test exercises two workers at capacity 1 and
verifies admission, ownership and drain behavior under contention. No live or staging concurrency
run has been recorded.

Ownership guard instrumentation and input throttling:

- `OwnershipGuard` records call count, Redis lookup time, cached input checks and stale-generation
  rejections, and logs `stats()` at session close (`backend/app/voice_worker.py`). Input frames use a
  throttled ownership check - roughly one Redis lookup per second at a 32 ms frame cadence instead of
  about 31 - while outbound sends and commits keep the full ownership path.
- Turn dispatch logs queue age and depth, and the turn queue records the wait before a turn starts
  (`backend/app/voice_turns.py`, `backend/app/deepgram_audio.py`).

## Blockers for a production claim

The passing numbers above come from mocked providers and protocol-level playout. They do not measure
live model, retrieval, or carrier playout latency, so they cannot alone support a production
readiness claim.

Exact access needed to close the gap:

1. Staging benchmark: a staging origin, a test user's session token
   (`ONEONE_BENCH_SESSION_TOKEN`), a published agent bound to a safe tool, and model plus Deepgram
   credentials. Then run, from the repository root:

   ```powershell
   backend/.venv/Scripts/python.exe scripts/benchmark_voice.py --origin https://STAGING_HOST --agent AGENT_ID --published --wav caller.wav --calls 2 --turns 10
   ```

   Run representative English and Hindi turns separately, and record ordinary turns, retrieval,
   blocking guardrails and tool calls at one call and at expected concurrency.

2. Carrier playout: Twilio credentials and a test number with Media Streams, to confirm a terminal
   reply is fully heard and that a barge-in during queued audio stays stopped.

3. Browser acoustic playout: a real audio device or a captured `AudioContext` trace to confirm the
   final word is audible and interrupted audio stays stopped end to end.

### Exact-release synthetic voice evidence

Use `--release-id rel_…` **in place of** `--published` to benchmark a specific published
configuration. The benchmark uses preview sessions pinned to that release; it does not follow
the currently published pointer. The output includes `release_identity` with the exact release
ID, the digest of its published configuration, the fixture PCM digest and the session match count.
The command fails if either runtime identity check mismatches, the release digest cannot be
reconfirmed, or any planned turn lacks a first-PCM measurement. Inspect both `passed` and
`release_identity.verified`: identity verification alone is not a latency pass. If the create response cannot prove this is
the requested pinned preview, the script will not open audio or send a cleanup request to its ID.
An unverified newly-created session may instead expire under the server's normal deadline.
Pinned samples also require the audio handshake to advertise 16 kHz mono PCM16 before the
fixture is sent.

Use only approved synthetic WAVs on an explicitly isolated test deployment with safe tool
fixtures, providers and notification endpoints. Preview is **not** an isolation boundary:
it can still invoke configured providers and tools. The receive-clock timing is the first
non-silent PCM frame at the benchmark client, **not** sound heard on a browser or PSTN handset.
Offline `--replay` never claims release evidence, and the legacy `--published` flag still tests
the moving published pointer without release verification. A release digest pins configuration,
not the secrets of revocable provider connections.
