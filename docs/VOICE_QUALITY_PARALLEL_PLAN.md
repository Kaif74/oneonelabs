# Voice quality repair plan for parallel agents

The goal is clear, uninterrupted browser speech with natural timing, reliable caller interruption, and intelligible 8 kHz phone audio. Start all six assignments below after the shared checkpoint. Give every agent this document and its assignment letter. One coordinator owns integration and the release decision.

## Before branching — coordinator

The audit used local HEAD `d82b1d3` plus uncommitted voice changes. A fresh checkout of that commit alone misses the player and other changes. Inspect the working tree, then make a local checkpoint on a new branch containing the following reviewed changes and this plan. Include the untracked worklet explicitly.

- `public/voice-playback.js`, `src/lib/audio-client.ts`, `src/lib/runtime-client.ts`, `src/components/agents/agent-preview.tsx`
- `backend/app/api/routes/runtime.py`, `backend/app/deepgram_audio.py`, `backend/app/speech_text.py`, `backend/app/voice_gateway.py`, `backend/app/voice_worker.py`, `backend/app/carrier_media.py`, `backend/app/telephony_media.py`
- `backend/tests/test_byok.py`, `backend/tests/test_speech_text.py`, `backend/tests/test_voice_hangup.py`

Review any newer edits separately. Exclude unrelated plans, logs, databases and credentials. Record the checkpoint SHA. Give every agent a separate worktree from that SHA, the same dependency versions, and an isolated test database. Confirm the worklet exists and the preview requests 48 kHz. Follow applicable AGENTS.md guidance, including reading the installed Next.js guide before frontend edits.

**Shared assignment prompt**

> Implement your assigned track from this plan. Start by reproducing its failure or recording a baseline. Edit only the listed files and your own new helpers and tests. Use fixtures for dependencies still being built. Send interface changes to the coordinator before changing shared contracts. Run focused regression tests and commit locally. Return your SHA, files changed, test commands and results, before/after measurements, and remaining live checks. Label simulated results. Use synthetic or approved test audio and keep credentials and customer content out of artifacts.

## Shared interfaces to freeze before parallel work

These are proposed additions. B and C can develop against fixtures immediately. E supplies the worker relay. The coordinator connects D and F to B and C after their first passes.

| Boundary | Contract | Owner |
|---|---|---|
| Audio format | Mono signed little-endian PCM16. Microphone at 16 kHz. Read reply rate from `audio.started.sample_rate`, default 16 kHz for older servers. Cover 16, 24 and 48 kHz. Keep binary framing compatible. | B and C |
| Reply identity | C generates one opaque `playback_id` per spoken reply including the greeting. Include it on start, synthesis completion and interruption. A worker ownership generation can cover many replies. | C |
| Browser feedback | B sends `{"type":"playback.progress","playback_id":"…","state":"playing","played_samples":9600}`. States are `playing`, `drained`, `stopped`. Count source samples rendered for this reply, excluding inserted silence. Report first render, at most every 100 ms thereafter, and once at termination. | B produces, E relays, C consumes |
| Compatibility | Enable feedback only after server capability advertisement in `audio.ready`. Support missing IDs, older clients, older workers and the local speech path. E negotiates relay support before forwarding new fields to strict parsers. C rejects stale IDs, regressions and impossible counts. | C and E |
| Resampling | F exports `new VoiceResampler(sourceRate, deviceRate)` from `public/voice-resampler.js`. Its `process(input, output, final)` takes mono Int16Array input, a preallocated Float32Array output and an end-of-input boolean. Return `{consumed, written, drained}` in samples. B retains unconsumed input and calls with empty input to flush. `reset()` discards history. | F supplies, B integrates |
| Speech formatting | D retains `StreamingSpeechText.push(text)` and `finish()`. Expose `deadline` as monotonic seconds or None and `release_due(now)` returning a safe phrase or an empty string. Advance or clear expired deadlines to avoid a busy loop. The coordinator owns timer wiring in the live event loop. | D |

Use `audio.ready.playback_feedback = true` for capability advertisement. Treat absent capability as disabled. Use monotonic clocks within each process. Correlate traces by session, playback ID and sequence. Never subtract unrelated server and browser timestamps. Distinguish provider synthesis completion, final rendered sample and physical speaker output.

## Parallel assignments

### A — Reproduction and measurement · codex/voice-quality-evidence

**Own** `scripts/benchmark_voice.py`, `backend/tests/voice_latency_fixture.py`, and a new standalone browser replay harness. Use the real worklet source. A owns the common replay fixtures. Other agents add their own focused tests.

1. Save a repeatable baseline using 50 packets of 20 ms at 48 kHz. Starting at packet 16, delay all remaining arrivals by 0, 50, 70, 100 or 150 ms. The prior simulation measured 0, 70.7, 92.0, 121.3 and 172.0 ms of internal silence respectively. Record the render block size and timing. This is a permanent delivery offset during one reply. Add separate short stalls followed by catch-up bursts and seeded random jitter.
2. Compare one identical provider response at provider ingress, browser receive and rendered output. Use a synthetic test session or approved test phrase. Reuse the same PCM for direct and streamed playback. Compare concatenated bytes before resampling and aligned waveforms afterward. Exclude intentional speech pauses from underrun counts.
3. Report first audible output, longest and total inserted silence, underruns, clipping, lost or repeated samples, interruption delay and failed turns. Include sample rate, active player, browser, provider model, network profile and concurrency.

**Done when** another agent can reproduce the baseline with one documented command. Deliver the fixture early, then rerun it on the integrated branch. Report missing live captures explicitly.

### B — Browser playback and startup · codex/voice-continuity

**Own** `public/voice-playback.js`, `src/lib/audio-client.ts`, `src/lib/runtime-client.ts`, `src/components/agents/agent-preview.tsx` and new player tests.

1. Start loading the worklet during the user gesture. Preserve initial frames while it initializes. Bound the wait and use the existing fallback if loading fails. Report the actual player and device rate in diagnostics. Exercise module failure, late loading, processor failure and tab suspension.
2. Reproduce the gap in A. With 20 ms packets, the current 60 ms threshold is reached about 40 ms after the first arrival. Recovery then waits for a larger buffer. Use measured arrival variation to choose startup and recovery thresholds. Test short fades at unavoidable discontinuities. Preserve pitch, word order and complete final syllables.
3. Bound queued audio by duration. Keep rendering work predictable. Report overruns and recover explicitly. Track each reply through first render, end-of-input, drain, stop and disconnect. Ignore stale acknowledgments. Exercise a short greeting below the startup threshold, rapid turn changes and manual stop during buffering.
4. Implement browser feedback against C's fixtures. Use a temporary test double for F in isolated tests. Integrate F on the combined branch and repeat A's matrix.

**Done when** the 50 ms case has zero inserted gaps, stable streams lose no samples, longer stalls improve over baseline, and stopping prevents old audio from resuming. Report any latency cost alongside continuity gains.

### C — Echo, turn ownership and interruptions · codex/voice-interruptions

**Own** `backend/app/deepgram_audio.py`, `backend/tests/test_voice_interim_barge_in.py`, `backend/tests/test_voice_barge_in.py`, `backend/tests/test_voice_hangup.py` and new turn-state tests.

1. Add reply identity and consume B's feedback in the direct browser path. Replace the lingering playback-pending flag with per-reply state. Keep a bounded fallback for disconnects, clients without acknowledgments and missing final events. Preserve carrier mark handling.
2. Reproduce cases where an echoed final transcript interrupts the agent even after interim filtering. Use recent rendered speech, timing and caller speech evidence to distinguish echo from deliberate interruptions. Exercise both Nova and Flux. Include genuine callers quoting the agent. Keep manual stop immediate.
3. Verify cancellation during model generation, synthesis, queued playback and tool execution. Preserve committed tool results. Keep stale audio and duplicate finals from starting a second turn. Coordinate any required runtime-history changes with the coordinator.

**Done when** speaker-only tests produce zero false stops and zero tool executions, genuine interruptions stop promptly, and back-to-back replies cannot clear each other's playback state. Return a table of misses and false positives.

### D — Synthesis phrasing · codex/voice-phrasing

**Own** `backend/app/speech_text.py`, `backend/tests/test_speech_text.py` and new formatter fixtures.

1. Reproduce the split after “Dr.” in “Your appointment is with Dr. Patel at 9 a.m. on Tuesday.” Cover titles, initials, decimals, prices, dates, phone numbers, Hindi punctuation, links, emoji and Markdown divided across model chunks.
2. Prefer sentence and clause boundaries. Introduce a measured time budget for the first phrase and subsequent pauses. Expose the deadline and safe release method for the coordinator. A stalled model must allow ready text to be released even if no new token arrives.
3. Compare the same voice and text with whole-sentence and streamed input. Preserve separators, spoken content and transcript formatting. Keep provider flushes at turn boundaries. Record time to first phrase and synthesis request counts.

**Done when** changing token boundaries preserves spoken content, titles remain attached to names, short replies finish once, and slow replies release useful speech before completion. Verify cancellation discards pending text.

### E — Delivery, worker timing and protocol · codex/voice-delivery

**Own** `backend/app/voice_protocol.py`, `backend/app/voice_gateway.py`, `backend/app/voice_worker.py`, `backend/tests/test_voice_workers.py`, `backend/tests/voice_worker_fixture.py` and new relay tests.

1. Carry C's optional identity and B's progress events in both directions. Validate progress size, type, bounds and ownership. Test mixed versions, malformed messages, stale generations and disconnects.
2. Measure per-frame ownership checks, queue age, audio duration queued and socket send time under concurrent text and audio. Compare direct and worker paths. Inject registry delays and slow browser writes. Establish whether they cause underruns before optimizing.
3. Preserve ownership fencing at send and commit. Prevent control traffic from delaying stop or corrupting audio ordering. Keep queues bounded and make overload observable. Recheck the worker lease-loss and terminal-drain tests.

**Done when** no stale worker sends or commits, slow consumers have bounded outcomes, and the report shows direct versus worker timing at the same concurrency. Document measured bottlenecks that remain.

### F — Audio fidelity and phone conversion · codex/voice-fidelity

**Own** `public/voice-resampler.js`, `backend/app/telephony_media.py`, `backend/app/carrier_media.py`, `backend/tests/test_telephony_media.py`, `backend/tests/test_carrier_media.py` and new signal tests.

1. Compare 16, 24 and 48 kHz source audio at 16, 24, 44.1 and 48 kHz device rates. Measure passband loss, aliases, drift and CPU use. Include a 10 kHz tone downsampled to 16 kHz and a low-frequency speech reference. Test identical rates for sample preservation.
2. Implement continuous band-limited conversion where needed. Preserve fractional phase and filter history across packets. Handle partial output, final filter delay, reset and interruption. Avoid per-sample allocations. Give B the module and an independent test command.
3. Verify the existing 16-to-8 kHz phone filter across randomized packet lengths, odd sample counts, reply tails, interruption and µ-law encoding. Compare phone-band speech against a trusted offline conversion. Recheck carrier timing and playback marks. Keep the phone adapter's input contract independent of browser output rates.

**Done when** split and contiguous input produce equivalent output, duration is correct after flushing, alias energy falls without material speech-band loss, and a stopped reply leaves no residual audio in the next one.

## Integration order and release decision

1. A publishes the baseline and fixtures. All tracks can begin immediately with independent tests. If only three agents are available, start A, B and C, then assign E, F and D as slots open.
2. Merge A and E, then C. Verify direct and worker sessions with old and new clients. Merge F and B together and rerun playback, echo and interruption cases. Merge D and have the coordinator wire its timer into `deepgram_audio.py`. Keep one pending model read, cancel it on interruption and avoid overlapping reads or duplicate flushes.
3. The coordinator owns integration edits to `backend/app/api/routes/runtime.py`, `backend/tests/test_byok.py` and cross-track files after branch handoff. Run `npm.cmd run typecheck` at the root and backend pytest suites for speech text, BYOK, voice, telephony and carrier media. Run A's harness in a real browser and verify the production build serves both worklet assets.
4. Compare the same fixed phrase directly from Deepgram and through the preview. Include laptop speakers, headphones, Bluetooth with microphone active, a busy browser tab, a real test call and concurrent sessions. Inspect the active device rate and playback mode. Use only authorized test numbers and provider accounts.

| Proposed release gate | Evidence to attach |
|---|---|
| First audible reply below 1.2 seconds p95 | At least 100 live ordinary turns per primary configuration, from end of caller speech to audible output. Report cold starts, knowledge/tool turns and failures separately. |
| No inserted gaps on stable delivery or the 50 ms offset fixture | Rendered waveform and underrun counts. Report 70–150 ms cases against the original baseline. |
| Genuine interruption below 250 ms p95 | Caller onset to last audible agent sample. Include missed stops and quoted phrases. |
| Zero self-interruptions in speaker-only trials | Echo-only greeting, full replies, delayed reflections and room noise. Report trial count. |
| Stable 30-minute conversation | Queue age, memory, drift, clipped endings, duplicate turns and recovery events. |
| Clear speech on real devices and a phone | Matched listening samples with names, numbers and short answers. Record intelligibility errors and listener preference. |

Roll out to a small preview group first. Keep the older player and 24 kHz request available for rollback. If audio gaps, false stops or response times regress, revert the affected track and repeat the same workload. Mark each gate passed, failed or unverified. Simulated provider timings qualify the test harness only.
