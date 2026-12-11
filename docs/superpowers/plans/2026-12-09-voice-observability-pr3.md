# Voice Observability PR 3 — Browser Summary, Player Metrics, and Carrier Send-to-Mark

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a bounded, capability-negotiated `playback.summary` message from the browser, compute real player evidence (underrun count + duration, drain queue depth, measured `performance.now()`↔`AudioContext.currentTime` offset, engine + output rate), thread `turn_id` into the reply player, record carrier send-to-mark outcomes, and prove with a replay loopback that a post-TTS audio gap surfaces as a delivery failure or underrun.

**Architecture:** The browser player (`src/lib/audio-client.ts` + `public/voice-playback.js`) accumulates a single terminal `PlaybackSummary` per reply and hands it to `agent-preview.tsx`, which sends it as `{type:"playback.summary", …}` only when `audio.ready.playback_summary` was advertised. The gateway (`voice_gateway.py`) forwards a summary only when the worker advertises the capability and the id is inside a widened, bounded known-id window, at most once per id and ≤1/s per connection; the socket-owning process records it once (gateway for the worker path, `stream_deepgram`/`BrowserVoiceIO` for the local path) and records a `missing` summary after a bounded wait. `carrier_media.py` stores the final-outbound send time with the drain mark and records `send_to_mark_ms`/`mark_outcome`. All telemetry is emitted through the PR 1 `app/telemetry.py` facade.

**Tech Stack:** TypeScript (Next.js browser client), AudioWorklet (`public/voice-playback.js`), Node 24 built-in test runner (`node --test`), Python 3.11 + FastAPI + Pydantic v2, pytest, OpenTelemetry 1.45.1 (PR 1 facade). Windows/PowerShell.

**Spec:** `docs/superpowers/specs/2026-12-09-voice-observability-design.md` (§4, §5, §9)
**Program index:** `docs/superpowers/plans/2026-12-09-voice-observability-program.md`
**Depends on:** PR 1 (`telemetry.py`, `logging_setup.py`, settings, ID contract — all landed on this branch).

**Contract with PR 1 and PR 2 (read before starting):**

- PR 3 **consumes** the PR 1 `app/telemetry.py` facade (`configure_telemetry`, `span`, `log_event`, `session_ref`, `allowed_attributes`, `get_tracer`, `get_meter`) and the PR 1 ID contract (`turn_id` = existing `t{n}`/`greeting`; `playback_id` = existing uuid4; join key `(session_ref, turn_id, playback_id)`). Do not rename or duplicate those helpers.
- PR 3 **must agree on IDs with PR 2**. `playback.summary` carries the same `playback_id` emitted by `audio.started`/`audio.completed` and the same `turn_id` emitted by `stream_deepgram`; the summary never mints a new id.
- PR 3 **must not edit PR 2's server stage files** (`voice_turns.py`, `runtime_stream.py`, and the stage-instrumentation regions of `deepgram_audio.py`). Edits to `deepgram_audio.py` are confined to the playback command handling, `audio.ready` capability fields, and reply identity bookkeeping.
- The message is **advisory**: it must never displace a control message or audio. This is the same contract as the existing `playback.progress` (see `test_voice_delivery.py::test_progress_flood_is_bounded_and_does_not_block_interrupt`).

## Global Constraints

- **Advisory, never blocking.** A summary is forwarded on the advisory path only. On a full queue, an unknown/stale/duplicate id, or a rate-limit hit, drop it, count it, and continue. It must never raise into the relay, fill a control queue, or delay a following `interrupt`/`end`.
- **No browser content in telemetry.** Only IDs, enums, durations, and counts leave the player. `engine` ∈ {worklet, buffer}, `status` ∈ {drained, stopped}, `timing_source` ∈ {aligned, proxy}. No text, audio, URL, or free-form string. `app.telemetry.allowed_attributes` is the enforced allowlist.
- **IDs are bounded.** `playback_id` 1–64 chars, `turn_id` optional 1–64 chars. Anything else is rejected before the private hop.
- **Backward compatible, capability-negotiated.** `audio.ready.playback_summary` absent means unsupported. Older workers never see the message; older clients never send it. `playback.progress` and the legacy `playback` ack are unchanged.
- **One terminal summary per playback id.** Unknown, stale, and duplicate ids are dropped and counted; a summary is never reassigned to a later reply.
- **Seconds units.** Every OTel histogram records seconds; `*_ms` names exist only on the wire message and in local variables.
- **Wire field names** are snake_case and mirror the spec §5 JSON exactly.
- **Commands.** Node tests run from the repo root: `node --test tests/<file>.mjs`. Backend pytest runs from `backend`: `.venv\Scripts\python.exe -m pytest tests/<file> -q`.
- **Windows/PowerShell.** Use `git add`/`git commit` exactly as written; do not amend or squash PR 1 history.

## Review Focus

- A **summary flood** against a stalled worker queue: the summary must be dropped while a following `interrupt` still forwards (mirror the existing progress-flood test).
- A **late/duplicate/stale summary**: attaches to the still-known reply or is dropped — never the next reply, never counted twice.
- **Clock offset**: `timing_source="aligned"` only when a stable offset is measured; an absent/unstable `AudioContext.currentTime` yields `proxy` with `clock_offset_ms=null`.
- **Carrier outcomes**: `after_clear` and `timeout` marks must not be recorded as a normal `drained`; a post-clear mark must not resurrect the reply.
- **Missing data**: an absent summary is recorded exactly once as `status="missing"` after the bounded wait, and never turns a completed reply into a user-visible failure.
- **No browser string reaches telemetry**: only enumerated values cross into spans/logs/metrics.

## File structure

```
src/lib/audio-client.ts                     modified  player metrics, summary assembly, frame builder
src/lib/voice-timeline.ts                   modified  recordPlaybackSummary (bounded fields only)
src/lib/runtime-client.ts                   modified  audio.ready.playback_summary capability type
src/components/agents/agent-preview.tsx     modified  advertise-gated send + turn_id binding
public/voice-playback.js                    modified  underrun count/duration + drain queue depth
scripts/replay_voice.mjs                    modified  loopback scenario (post-TTS gap)
tests/audio-client.test.mjs                 modified  player clock/underrun/summary tests
tests/voice-playback.test.mjs               modified  worklet underrun/drain tests
tests/voice-timeline.test.mjs               new       timeline bounded-fields test
tests/voice-replay-loopback.test.mjs        new       loopback delivery-failure test
backend/app/voice_protocol.py               modified  PlaybackSummary model + capability
backend/app/voice_gateway.py                modified  relay gating + worker-path recording
backend/app/deepgram_audio.py               modified  local-path consumption + missing data
backend/app/carrier_media.py                modified  send-to-mark + mark outcome + telemetry
backend/app/voice_playback_metrics.py       new       shared playback/carrier instruments
backend/tests/test_playback.py              modified  protocol + capability tests
backend/tests/test_voice_delivery.py        modified  relay gating/window/flood tests
backend/tests/test_voice_turn_state.py      modified  local consumption + missing-data tests
backend/tests/test_carrier_media.py         modified  send-to-mark + outcome tests
```

> `backend/app/voice_playback_metrics.py` is the only new server file. It exists so the gateway (worker path) and `stream_deepgram` (local path) record each observation **once** with one instrument definition, instead of importing playback concerns into PR 2's stage modules.

---

### Task 1: Player diagnostics — clock offset, underrun accounting, drain queue depth

**Files:**
- Modify: `src/lib/audio-client.ts` (`PcmPlayerOptions`, `PlaybackDiagnostics`, `createPcmPlayer`, `diagnostics`)
- Test: `tests/audio-client.test.mjs`

**Interfaces:**
- Consumes: the existing `FakeAudioContext`/`FakeAudioWorkletNode` test doubles.
- Produces:
  ```ts
  export type PlaybackTimingSource = "aligned" | "proxy";
  export interface PlaybackDiagnostics {
    player: "worklet" | "buffer" | "pending";
    deviceRate: number;
    sourceRate: number;
    overruns: number;
    underruns: number;          // NEW: count of render stalls for the current reply
    underrunMs: number;         // NEW: summed stalled duration for the current reply
    queueDepthSamples: number;  // NEW: source samples queued when the reply drained/stopped
    clockOffsetMs: number | null;    // NEW: performance.now() - audioClock*1000
    timingSource: PlaybackTimingSource; // NEW
  }
  export interface PcmPlayerOptions {
    loadResampler?: () => Promise<VoiceResamplerCtor | null>;
    workletLoadBoundMs?: number;
    now?: () => number;                    // NEW test seam; default () => performance.now()
    audioClock?: () => number | null;      // NEW test seam; default () => context.currentTime
    clockStabilityMs?: number;             // NEW: max drift for "aligned" (default 25)
  }
  ```

- [ ] **Step 1: Write the failing tests**

Add to `tests/audio-client.test.mjs`:

```js
test("diagnostics expose a stable clock offset, underruns and drain queue depth", async () => {
  const clock = { perf: 1000 };
  const player = createPcmPlayer(16000, {
    workletLoadBoundMs: 1000,
    now: () => clock.perf,
    audioClock: () => lastContext().currentTime,
  });
  await tick();
  // performance.now() and the audio clock advance together: a stable offset.
  clock.perf = 1500;
  lastContext().currentTime = 0.5;
  player.beginReply("reply-1");
  player.play(chunk(480));
  player.finish();
  lastContext().sources[0].onended();
  const diag = player.diagnostics();
  assert.equal(diag.timingSource, "aligned");
  assert.equal(typeof diag.clockOffsetMs, "number");
  assert.equal(diag.underruns, 0);
  assert.equal(diag.underrunMs, 0);
  assert.equal(diag.queueDepthSamples, 0);
  player.close();
});

test("an unusable audio clock reports a proxy timing source", async () => {
  const player = createPcmPlayer(16000, {
    workletLoadBoundMs: 1000,
    now: () => 0,
    audioClock: () => null,
  });
  await tick();
  player.beginReply("reply-1");
  player.play(chunk(480));
  const diag = player.diagnostics();
  assert.equal(diag.timingSource, "proxy");
  assert.equal(diag.clockOffsetMs, null);
  player.close();
});
```

- [ ] **Step 2: Run them to verify they fail**

Run: `node --test tests/audio-client.test.mjs`
Expected: FAIL with `AssertionError [ERR_ASSERTION]: undefined !== 'aligned'` (or `0 !== undefined`) on the new diagnostics fields.

- [ ] **Step 3: Implement**

Add `PlaybackTimingSource` and the new `PlaybackDiagnostics`/`PcmPlayerOptions` members. In `createPcmPlayer`, derive `const nowFn = options.now ?? (() => performance.now());` and `const clockFn = options.audioClock ?? (() => context.currentTime);`. Measure the offset twice (at player creation and at the first successful render) and mark `aligned` only when both samples exist, are finite, and differ by ≤ `clockStabilityMs`; otherwise `null` + `"proxy"`. Track `underruns`/`underrunMs` (replaced `underrun` boolean usage) and capture `queueDepthSamples` at the terminal drain/stop. Return all fields from `diagnostics()`.

- [ ] **Step 4: Run them to verify they pass**

Run: `node --test tests/audio-client.test.mjs`
Expected: all tests pass, including the pre-existing ones.

- [ ] **Step 5: Commit**

```bash
git add src/lib/audio-client.ts tests/audio-client.test.mjs
git commit -m "feat: expose player clock offset, underruns and drain queue depth"
```

---

### Task 2: Worklet underrun count/duration and drain queue depth

**Files:**
- Modify: `public/voice-playback.js`
- Test: `tests/voice-playback.test.mjs`

**Interfaces:**
- Consumes: the existing `runFixture()` vm-sandbox harness.
- Produces (worklet output messages, additive fields):
  ```js
  { type: "underrun", playbackId, underrunMs }          // NEW: one per render stall
  { type: "progress", state: "drained", ..., queueDepthSamples } // NEW field on the terminal drain
  ```

- [ ] **Step 1: Write the failing tests**

Add to `tests/voice-playback.test.mjs`:

```js
test("a delivery stall reports underrun count and duration", () => {
  const result = runFixture({ delayMs: 150 });
  const underruns = result.messages.filter((m) => m.type === "underrun");
  assert.ok(underruns.length >= 1, "expected an underrun report");
  assert.ok(underruns[0].underrunMs > 0);
  assert.equal(underruns[0].playbackId, "reply-1");
});

test("the terminal drain reports the queue depth at drain", () => {
  const result = runFixture({ delayMs: 0 });
  const drained = result.messages.find((m) => m.state === "drained");
  assert.equal(drained.queueDepthSamples, 0);
});
```

- [ ] **Step 2: Run them to verify they fail**

Run: `node --test tests/voice-playback.test.mjs`
Expected: FAIL with `AssertionError [ERR_ASSERTION]: expected an underrun report` (no `underrun` message is emitted today).

- [ ] **Step 3: Implement**

In `VoicePlayback.reset()` track `this.pendingUnderrunFrames = 0` and `this.underrunFrames = 0`. In `process()`, when a started reply becomes not-playing with `this.available === 0` and `!this.finished`, accumulate the stalled device frames; when playback resumes (or the reply terminates), emit `{ type: "underrun", playbackId: this.playbackId, underrunMs: this.underrunFrames / sampleRate * 1000 }` once and reset the counter. Include `queueDepthSamples: this.available` (source-rate samples) in the terminal `report(state, …)` call in `terminate()`.

- [ ] **Step 4: Run them to verify they pass**

Run: `node --test tests/voice-playback.test.mjs`
Expected: all tests pass, including the existing baseline/stall tests.

- [ ] **Step 5: Commit**

```bash
git add public/voice-playback.js tests/voice-playback.test.mjs
git commit -m "feat: report worklet underruns and drain queue depth"
```

---

### Task 3: Player summary assembly, `onSummary`, and `turn_id` binding

**Files:**
- Modify: `src/lib/audio-client.ts` (`PlaybackSummary`, `PcmPlayer`, `beginReply`, `play`/`finish`/`stop` terminal paths)
- Test: `tests/audio-client.test.mjs`

**Interfaces:**
- Consumes: `PlaybackDiagnostics` and the worklet `underrun`/`drained` messages from Tasks 1–2.
- Produces:
  ```ts
  export interface PlaybackSummary {
    playbackId: string;
    turnId: string | null;
    status: "drained" | "stopped";
    engine: "worklet" | "buffer";
    sampleRate: number;
    firstRenderMs: number;
    engineSeconds: number;
    underruns: number;
    underrunMs: number;
    droppedSamples: number;
    queueDepthSamples: number;
    timingSource: PlaybackTimingSource;
    captureEndMs: number | null;   // always null until a validated local speech-end exists
  }
  export interface PcmPlayer {
    beginReply: (playbackId: string | null, turnId?: string | null) => void;
    onSummary?: (summary: PlaybackSummary) => void;
    // ...existing members unchanged
  }
  ```

- [ ] **Step 1: Write the failing tests**

Add to `tests/audio-client.test.mjs`:

```js
test("a completed reply emits exactly one bounded playback summary", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  const summaries = [];
  player.onSummary = (value) => summaries.push(value);
  await tick();
  player.beginReply("reply-1", "t3");
  player.play(chunk(480));
  player.finish();
  FakeAudioWorkletNode.instances[0].port.onmessage({
    data: { type: "progress", state: "drained", playbackId: "reply-1",
            playedSamples: 480, first: false, revision: 1, queueDepthSamples: 0 },
  });
  await tick();
  assert.equal(summaries.length, 1);
  assert.equal(summaries[0].playbackId, "reply-1");
  assert.equal(summaries[0].turnId, "t3");
  assert.equal(summaries[0].engine, "worklet");
  assert.equal(summaries[0].status, "drained");
  assert.equal(summaries[0].sampleRate, 16000);
  assert.equal(summaries[0].captureEndMs, null);
  player.close();
});

test("a manual stop emits a stopped summary and never a drain summary", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  const summaries = [];
  player.onSummary = (value) => summaries.push(value);
  await tick();
  player.beginReply("reply-2", "t4");
  player.play(chunk(480));
  player.stop();
  await tick();
  assert.equal(summaries.length, 1);
  assert.equal(summaries[0].status, "stopped");
  assert.equal(summaries[0].turnId, "t4");
  player.close();
});
```

- [ ] **Step 2: Run them to verify they fail**

Run: `node --test tests/audio-client.test.mjs`
Expected: FAIL with `TypeError: player.onSummary is not a function` (or `summaries.length` `0 !== 1`).

- [ ] **Step 3: Implement**

Store `turnId` in `beginReply(playbackId, turnId = null)`. Accumulate `firstRenderMs` (wall clock from `nowFn()` at `beginReply` to the first render) and `engineSeconds` (`nowFn()` at the terminal event minus reply start, in seconds). On the first terminal event per reply — drain in `handleWorkletMessage`/`source.onended`/`finish`, or `stop()` — build one `PlaybackSummary` from `diagnostics()` plus the reply's own `underruns`/`underrunMs`, set `engine` from `mode` (`"worklet" | "buffer"`), and call `player.onSummary?.(summary)` at most once. Guard with a `replySummarySent` flag reset in `beginReply`.

- [ ] **Step 4: Run them to verify they pass**

Run: `node --test tests/audio-client.test.mjs`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add src/lib/audio-client.ts tests/audio-client.test.mjs
git commit -m "feat: assemble one playback summary per reply with turn binding"
```

---

### Task 4: Bounded timeline recording of playback summaries

**Files:**
- Modify: `src/lib/voice-timeline.ts`
- Test: `tests/voice-timeline.test.mjs` (new)

**Interfaces:**
- Consumes: `PlaybackSummary` (Task 3), existing `recordVoiceEvent`.
- Produces:
  ```ts
  export interface PlaybackSummaryDetail {
    engine: string; status: string; timingSource: string;
    underruns: number; underrunMs: number; queueDepthSamples: number;
  }
  export function recordPlaybackSummary(summary: {
    playbackId: string; turnId: string | null;
    timingSource: string; engine: string; status: string;
    underruns: number; underrunMs: number; queueDepthSamples: number;
  }): void;
  ```

- [ ] **Step 1: Write the failing test**

Create `tests/voice-timeline.test.mjs`:

```js
import assert from "node:assert/strict";
import test from "node:test";

globalThis.window = globalThis;
const { recordPlaybackSummary, voiceTimeline, clearVoiceTimeline } = await import(
  "../src/lib/voice-timeline.ts"
);

test("recordPlaybackSummary keeps only bounded, enumerated fields", () => {
  clearVoiceTimeline();
  recordPlaybackSummary({
    playbackId: "reply-1", turnId: "t3", timingSource: "proxy",
    engine: "buffer", status: "drained", underruns: 2, underrunMs: 140,
    queueDepthSamples: 0,
    // @ts-expect-error hostile extra keys must never be recorded
    secret: "SECRET_TRANSCRIPT",
  });
  const entry = voiceTimeline().at(-1);
  assert.equal(entry.type, "playback.summary");
  assert.equal(entry.playbackId, "reply-1");
  assert.equal(entry.turnId, "t3");
  assert.deepEqual(entry.detail, {
    timingSource: "proxy", engine: "buffer", status: "drained",
    underruns: 2, underrunMs: 140, queueDepthSamples: 0,
  });
  assert.ok(!JSON.stringify(entry).includes("SECRET_TRANSCRIPT"));
});
```

- [ ] **Step 2: Run it to verify it fails**

Run: `node --test tests/voice-timeline.test.mjs`
Expected: FAIL with `TypeError: recordPlaybackSummary is not a function`.

- [ ] **Step 3: Implement**

Add `recordPlaybackSummary` that copies **only** the enumerated fields into `recordVoiceEvent("playback.summary", { playbackId, turnId, detail })`. Never spread the caller's object. The existing `MAX_ENTRIES = 512` bound still applies.

- [ ] **Step 4: Run it to verify it passes**

Run: `node --test tests/voice-timeline.test.mjs`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add src/lib/voice-timeline.ts tests/voice-timeline.test.mjs
git commit -m "feat: record bounded playback summaries on the voice timeline"
```

---

### Task 5: Capability type, summary frame builder, and component wiring

**Files:**
- Modify: `src/lib/runtime-client.ts` (`RuntimeEvent` `audio.ready`)
- Modify: `src/lib/audio-client.ts` (`buildPlaybackSummaryFrame`)
- Modify: `src/components/agents/agent-preview.tsx` (advertise-gated send, `beginReply` with `turn_id`, `onSummary`)
- Test: `tests/audio-client.test.mjs`

**Interfaces:**
- Consumes: `PlaybackSummary` (Task 3); the server capability field.
- Produces:
  ```ts
  // runtime-client.ts
  | { type: "audio.ready"; /* ...existing... */ playback_summary?: boolean }

  // audio-client.ts
  export function buildPlaybackSummaryFrame(summary: PlaybackSummary): {
    type: "playback.summary";
    playback_id: string;
    turn_id?: string;
    status: "drained" | "stopped";
    engine: "worklet" | "buffer";
    sample_rate: number;
    first_render_ms: number;
    engine_seconds: number;
    underruns: number;
    underrun_ms: number;
    dropped_samples: number;
    queue_depth_samples: number;
    timing_source: "aligned" | "proxy";
    capture_end_ms?: number;
  };
  ```

- [ ] **Step 1: Write the failing tests**

Add to `tests/audio-client.test.mjs`:

```js
import { buildPlaybackSummaryFrame } from "../src/lib/audio-client.ts";

test("summary frame is snake_case, bounded and omits absent capture_end_ms", () => {
  const frame = buildPlaybackSummaryFrame({
    playbackId: "reply-1", turnId: "t3", status: "drained", engine: "worklet",
    sampleRate: 48000, firstRenderMs: 128.4, engineSeconds: 4.21, underruns: 2,
    underrunMs: 140, droppedSamples: 0, queueDepthSamples: 0,
    timingSource: "aligned", captureEndMs: null,
  });
  assert.deepEqual(frame, {
    type: "playback.summary", playback_id: "reply-1", turn_id: "t3",
    status: "drained", engine: "worklet", sample_rate: 48000,
    first_render_ms: 128.4, engine_seconds: 4.21, underruns: 2, underrun_ms: 140,
    dropped_samples: 0, queue_depth_samples: 0, timing_source: "aligned",
  });
  assert.equal("capture_end_ms" in frame, false);
});

test("summary frame clamps counts to non-negative integers", () => {
  const frame = buildPlaybackSummaryFrame({
    playbackId: "reply-1", turnId: null, status: "stopped", engine: "buffer",
    sampleRate: 16000, firstRenderMs: 0, engineSeconds: 0, underruns: -5,
    underrunMs: -1, droppedSamples: 1.6, queueDepthSamples: -2,
    timingSource: "proxy", captureEndMs: null,
  });
  assert.equal(frame.underruns, 0);
  assert.equal(frame.underrun_ms, 0);
  assert.equal(frame.dropped_samples, 2);
  assert.equal(frame.queue_depth_samples, 0);
  assert.equal("turn_id" in frame, false);
});
```

- [ ] **Step 2: Run them to verify they fail**

Run: `node --test tests/audio-client.test.mjs`
Expected: FAIL with `TypeError: buildPlaybackSummaryFrame is not a function`.

- [ ] **Step 3: Implement**

Add `playback_summary?: boolean` to the `audio.ready` member of `RuntimeEvent`. Implement `buildPlaybackSummaryFrame` with explicit field mapping and `Math.max(0, Math.round(x))` for counts; omit `turn_id` when null/empty and `capture_end_ms` unless it is a finite number. In `agent-preview.tsx`: extend `voiceEngine` state (or a ref) with `playbackSummarySupported`; set it in the `audio.ready` branch from `payload.playback_summary === true`; in `audio.started`, call `playerRef.current?.beginReply(id, payload.turn_id ?? null)`; set `player.onSummary` to `recordPlaybackSummary(...)` and, only when `playbackSummarySupported` and the socket is OPEN, `socket.send(JSON.stringify(buildPlaybackSummaryFrame(summary)))`. Keep the existing `onProgress` path and legacy `playback` ack untouched.

- [ ] **Step 4: Run it to verify it passes, then typecheck**

Run: `node --test tests/audio-client.test.mjs`
Expected: all tests pass.
Run: `npx tsc --noEmit`
Expected: exit 0 (no type errors).

- [ ] **Step 5: Commit**

```bash
git add src/lib/runtime-client.ts src/lib/audio-client.ts src/components/agents/agent-preview.tsx tests/audio-client.test.mjs
git commit -m "feat: send playback summaries only when the server advertises support"
```

---

### Task 6: Replay loopback scenario for a post-TTS audio gap

**Files:**
- Modify: `scripts/replay_voice.mjs` (`loopbackScenarios`, `selectScenarios`)
- Test: `tests/voice-replay-loopback.test.mjs` (new)

**Interfaces:**
- Consumes: exported `simulate`, `analyze`, `makeSignal`, `buildSchedule` (already exported).
- Produces: exported `loopbackScenarios(): Scenario[]` and a `loopback` CLI scenario whose report carries `delivery_failure` metrics (`underruns > 0`, `inserted_silence_total_ms > 0`, `lost_source_samples === 0`).

- [ ] **Step 1: Write the failing test**

Create `tests/voice-replay-loopback.test.mjs`:

```js
// Loopback acceptance: a gap injected after healthy model+TTS timings must
// surface as a delivery failure / playback underrun, not silent data loss.
import assert from "node:assert/strict";
import test from "node:test";

import {
  simulate,
  analyze,
  makeSignal,
  buildSchedule,
  loopbackScenarios,
} from "../scripts/replay_voice.mjs";

const SOURCE_RATE = 48000;
const DEVICE_RATE = 48000;
const RENDER_FRAMES = 128;
const PACKET_MS = 20;
const PACKETS = 50;

test("a post-TTS audio gap is a delivery failure with a bounded underrun", () => {
  const packetSamples = (SOURCE_RATE * PACKET_MS) / 1000;
  const signal = makeSignal(PACKETS * packetSamples, SOURCE_RATE);
  // Healthy to packet 30, then a 200 ms delivery gap (the post-TTS stall).
  const arrivals = buildSchedule({ packets: PACKETS, packetMs: PACKET_MS, stalls: [{ atIndex: 30, ms: 200 }] });
  const run = simulate({ signal, sourceRate: SOURCE_RATE, deviceRate: DEVICE_RATE,
                         renderFrames: RENDER_FRAMES, arrivals, packetMs: PACKET_MS });
  const metrics = analyze({ run, signal, sourceRate: SOURCE_RATE,
                            deviceRate: DEVICE_RATE, renderFrames: RENDER_FRAMES });
  assert.ok(metrics.underruns > 0, "gap must register as an underrun");
  assert.ok(metrics.inserted_silence_total_ms > 0, "gap must register inserted silence");
  assert.equal(metrics.lost_source_samples, 0, "no source samples may be lost");
  assert.equal(metrics.failed_turns + (metrics.turn_completed ? 1 : 0), 1);
});

test("the loopback scenario is exportable and classified as a delivery failure", () => {
  const [scenario] = loopbackScenarios();
  assert.equal(scenario.name, "loopback-post-tts-gap");
  assert.ok(scenario.metrics.underruns >= 1);
});
```

- [ ] **Step 2: Run it to verify it fails**

Run: `node --test tests/voice-replay-loopback.test.mjs`
Expected: FAIL with `TypeError: loopbackScenarios is not a function` (the metric assertions may also fail before the scenario is added).

- [ ] **Step 3: Implement**

Add `loopbackScenarios()` returning one `runScenario("loopback-post-tts-gap", { startIndex: 0, stalls: [{ atIndex: 30, ms: 200 }], notes: "healthy timings then a 200 ms post-TTS delivery gap" })`. Register `loopback: loopbackScenarios` in `selectScenarios`'s `all` map and update the error string and `--scenario` help text. Export `loopbackScenarios` alongside the existing exports.

- [ ] **Step 4: Run it to verify it passes**

Run: `node --test tests/voice-replay-loopback.test.mjs`
Expected: 2 passed.
Run: `node scripts/replay_voice.mjs --scenario loopback`
Expected: exit 0, one scenario line showing `underruns>=1` and non-zero `inserted_total`.

- [ ] **Step 5: Commit**

```bash
git add scripts/replay_voice.mjs tests/voice-replay-loopback.test.mjs
git commit -m "test: add loopback scenario for a post-tts audio gap"
```

---

### Task 7: Protocol — `PlaybackSummary` model and capability field

**Files:**
- Modify: `backend/app/voice_protocol.py`
- Test: `backend/tests/test_playback.py`

**Interfaces:**
- Consumes: `VoiceMessage`, `MAX_PLAYBACK_ID_CHARS`, `MAX_PLAYBACK_SAMPLES`, `VoiceProtocolError`.
- Produces:
  ```python
  MAX_SUMMARY_MS = 86_400_000          # 24 h bound on any *_ms field
  MAX_SUMMARY_SECONDS = 3600.0
  MAX_SUMMARY_UNDERRUNS = 1_000_000

  class PlaybackSummary(VoiceMessage):
      # model_config = ConfigDict(extra="forbid", strict=True)
      type: Literal["playback.summary"] = "playback.summary"
      playback_id: str            # 1..MAX_PLAYBACK_ID_CHARS
      turn_id: str | None         # 1..64, optional
      status: Literal["drained", "stopped"]
      engine: Literal["worklet", "buffer"]
      sample_rate: int            # 8000..96000
      first_render_ms: float      # 0..MAX_SUMMARY_MS
      engine_seconds: float       # 0..MAX_SUMMARY_SECONDS
      underruns: int              # 0..MAX_SUMMARY_UNDERRUNS
      underrun_ms: float          # 0..MAX_SUMMARY_MS
      dropped_samples: int        # 0..MAX_PLAYBACK_SAMPLES
      queue_depth_samples: int    # 0..MAX_PLAYBACK_SAMPLES
      timing_source: Literal["aligned", "proxy"]
      capture_end_ms: float | None  # 0..MAX_SUMMARY_MS, optional

  def playback_summary_from_command(command: dict[str, Any], *, generation: int) -> PlaybackSummary: ...

  # AudioReady gains (absent = unsupported):
  playback_summary: bool = Field(default=False, exclude_if=lambda value: not value)
  ```

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_playback.py`:

```python
def test_playback_summary_round_trips_through_the_protocol():
    summary = playback_summary_from_command(_SUMMARY, generation=3)
    assert summary.playback_id == "reply-1" and summary.turn_id == "t3"
    assert summary.underruns == 2 and summary.timing_source == "aligned"
    assert json.loads(summary.model_dump_json())["type"] == "playback.summary"
    command = json.loads(command_payload(parse_message(summary.model_dump_json())))
    assert command["type"] == "playback.summary"
    assert command["capture_end_ms"] == 4120.5
    assert command["queue_depth_samples"] == 0


@pytest.mark.parametrize("bad", [
    {"playback_id": ""}, {"playback_id": "x" * 65}, {"turn_id": ""}, {"turn_id": "x" * 65},
    {"status": "paused"}, {"engine": "pending"}, {"sample_rate": 4000}, {"sample_rate": 100_000},
    {"first_render_ms": -1}, {"first_render_ms": float("inf")}, {"engine_seconds": -0.1},
    {"underruns": -1}, {"underruns": True}, {"underrun_ms": -1}, {"dropped_samples": -1},
    {"queue_depth_samples": 10**13}, {"timing_source": "guess"}, {"capture_end_ms": -1},
    {"extra": 1},
])
def test_playback_summary_rejects_bad_fields(bad):
    with pytest.raises(VoiceProtocolError):
        playback_summary_from_command({**_SUMMARY, **bad}, generation=1)


def test_audio_ready_advertises_playback_summary_without_breaking_legacy():
    capable = AudioReady(
        generation=1, session={}, sample_rate=16000, stt_provider="s",
        tts_provider="t", worker_id="w", worker_pid=1, playback_summary=True,
    )
    assert message_to_event(parse_message(capable.model_dump_json()))["playback_summary"] is True
    legacy = AudioReady(
        generation=1, session={}, sample_rate=16000, stt_provider="s",
        tts_provider="t", worker_id="w", worker_pid=1,
    )
    assert "playback_summary" not in message_to_event(parse_message(legacy.model_dump_json()))
```

where `_SUMMARY` is the spec §5 JSON example (added at module top of the test).

- [ ] **Step 2: Run it to verify it fails**

Run (from `backend`): `.venv\Scripts\python.exe -m pytest tests/test_playback.py -q`
Expected: FAIL with `ImportError: cannot import name 'playback_summary_from_command'`.

- [ ] **Step 3: Implement**

Add the constants, `PlaybackSummary` (mirror the `PlaybackProgress` strict config: `extra="forbid"`, `strict=True`), `playback_summary_from_command` (explicit field reads like `playback_progress_from_command`, raising `VoiceProtocolError` on `ValidationError`), the capability field on `AudioReady`, the `playback_summary=bool(event.get("playback_summary", False))` line in `event_to_message`'s `audio.ready` branch, the `event["playback_summary"] = True` line in `message_to_event`'s `AudioReady` branch, a `command_payload` branch, and add `PlaybackSummary` to `VoiceMessageUnion`.

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_playback.py -q`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_protocol.py backend/tests/test_playback.py
git commit -m "feat: add strict playback.summary protocol message and capability"
```

---

### Task 8: Gateway relay gating and worker-path recording

**Files:**
- Create: `backend/app/voice_playback_metrics.py`
- Modify: `backend/app/voice_gateway.py` (`_relay_connected`: `summary_enabled`, known-id window, rate limit, forward/record)
- Test: `backend/tests/test_voice_delivery.py`

**Interfaces:**
- Consumes: `app.playback.PlaybackTracker` (`confirm`, FINISHED/CLEARED), `playback_summary_from_command`, `app.telemetry` (`span`, `log_event`, `get_meter`, `session_ref`).
- Produces:
  ```python
  # voice_playback_metrics.py
  def record_playback_summary(*, summary: PlaybackSummary, session_ref: str | None = None) -> None: ...
  def record_missing_summary(*, playback_id: str | None, turn_id: str | None,
                             session_ref: str | None = None) -> None: ...
  def record_carrier_mark(*, outcome: str, send_to_mark_ms: float,
                          playback_id: str | None = None,
                          session_ref: str | None = None) -> None: ...
  ```
  Instruments: counter `voice.playback.summaries{status}`; counters `voice.playback.underruns`,
  `voice.playback.overruns`; histograms `voice.playback.duration` (s), `voice.playback.underrun.duration` (s);
  counter `voice.carrier.marks{outcome}`; histogram `voice.carrier.mark.duration` (s). Spans
  `voice.playback`, `voice.carrier.playback` carry `playback_id`/`turn_id`/`session_ref`.
- Gateway relay: `summary_enabled: bool`, `summary_tracker = PlaybackTracker(max_recent=3)`, `summary_last_at: float`, `summary_forwarded/summary_rejected` counters, and `PLAYBACK_SUMMARY_GRACE_SECONDS = 5.0`.

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_voice_delivery.py` (extend `_ready` with `summary: bool = False` that sets `playback_summary=summary` on the `AudioReady`):

```python
def test_relay_forwards_one_summary_only_with_capability_and_known_id():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        await _ready(browser, worker, admission, feedback=True, summary=True)
        worker.sent.append(AudioReady(
            generation=admission.generation, session={}, sample_rate=48000,
            stt_provider="s", tts_provider="t", worker_id="w", worker_pid=1,
            playback_id=None, playback_summary=True,
        ).model_dump_json())
        # ...worker emits audio.started for reply-1; browser sends two summaries...
        browser.push(_summary_command("reply-1"))
        await _wait_for(lambda: _forwarded(worker, "playback.summary"))
        browser.push(_summary_command("reply-1"))          # duplicate id: dropped
        browser.push(_summary_command("unknown-reply"))    # unknown id: dropped
        await asyncio.sleep(0.05)
        forwarded = [i for i in worker.forwarded() if i.get("type") == "playback.summary"]
        assert len(forwarded) == 1 and forwarded[0]["playback_id"] == "reply-1"
    asyncio.run(run())


def test_relay_drops_summary_for_older_worker_without_capability():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        await _ready(browser, worker, admission, feedback=True, summary=False)
        # ...audio.started reply-1...
        browser.push(_summary_command("reply-1"))
        await asyncio.sleep(0.05)
        assert not [i for i in worker.forwarded() if i.get("type") == "playback.summary"]
    asyncio.run(run())


def test_summary_flood_does_not_block_a_following_interrupt():
    async def run():
        browser, worker = FeedBrowser(), FeedWorker()
        admission = _admission()
        await _ready(browser, worker, admission, feedback=True, summary=True)
        # ...audio.started reply-1; worker.gate.clear() to stall the sender...
        for _ in range(20):
            browser.push(_summary_command("reply-1"))
        browser.push({"type": "interrupt", "request_id": "stop"})
        await _wait_for(lambda: _forwarded(worker, "interrupt", key="request_id"))
    asyncio.run(run())
```

Add `_summary_command(playback_id)` returning the spec §5 JSON plus `{"type": "playback.summary"}` and a `_forwarded(worker, kind, key=None)` helper.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_delivery.py -q`
Expected: FAIL (no summary is forwarded today) with an assertion/timeout on `playback.summary`.

- [ ] **Step 3: Implement**

Set `summary_enabled = True` when `audio.ready` carries the capability. In `browser_reader`, add a `kind == "playback.summary"` branch **before** the generic `else`: if `not summary_enabled` → `summary_rejected += 1; continue`; parse with `playback_summary_from_command`; require `summary.playback_id in known_summary_ids`; enforce ≤1/s with `summary_last_at`; accept once per id using `summary_tracker.confirm(id, FINISHED/CLEARED)`; then `to_worker.put_nowait(("json", summary.model_dump_json()))` inside `try/except asyncio.QueueFull → summary_rejected += 1; continue`. Continue (never raise). Reuse/extend the window from the `audio.started` branch to keep up to 3 ids and drop entries older than `PLAYBACK_SUMMARY_GRACE_SECONDS`. Call `voice_playback_metrics.record_playback_summary(...)` when the summary is accepted by the gateway (worker path owner). Add the `except` handling so a malformed summary is counted, not raised.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_delivery.py -q`
Expected: all tests pass, including the existing progress tests.

- [ ] **Step 5: Commit**

```bash
git add backend/app/voice_playback_metrics.py backend/app/voice_gateway.py backend/tests/test_voice_delivery.py
git commit -m "feat: relay playback summaries behind the capability with bounded ownership"
```

---

### Task 9: Local-path consumption, missing data, and reply identity bookkeeping

**Files:**
- Modify: `backend/app/deepgram_audio.py` (`receive_browser` `playback.summary` branch, `handle_playback_summary`, `_ReplyState.summary_*`, `audio.ready` capability, terminal wait)
- Test: `backend/tests/test_voice_turn_state.py`

**Interfaces:**
- Consumes: `playback_summary_from_command`, `voice_playback_metrics`, the `_ReplyState`/`reply_for` seams.
- Produces:
  ```python
  # _ReplyState gains:
  summary_recorded: bool = False
  summary_status: str | None = None        # "drained" | "stopped"
  summary_turn_id: str | None = None

  # module-level:
  _PLAYBACK_SUMMARY_WAIT_SECONDS = 4.0

  async def handle_playback_summary(self, command: dict) -> None: ...   # nested in stream_deepgram
  ```
  `handle_playback_summary` validates in-process, correlates via `reply_for(playback_id)` and a `turn_id` equality check when both are present, records exactly once, and sets `summary_recorded`. `finish_terminal_reply` waits up to `_PLAYBACK_SUMMARY_WAIT_SECONDS` for the terminal reply's summary and, when absent, calls `record_missing_summary` once. `audio.ready` gains `"playback_summary": True`.

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_voice_turn_state.py` (using the existing `voice_session` fixture and `IO.send_control`):

```python
def test_local_path_records_one_summary_and_rejects_duplicates(monkeypatch):
    async def run():
        async with voice_session(monkeypatch, auto_audio=False) as (_fake, io):
            # ...drive a turn so an audio.started for a known reply_id is emitted...
            reply_id = io.typed("audio.started")[-1]["playback_id"]
            io.send_control(_summary_command(reply_id, "t1"))
            await io.wait_until(lambda: _recorded_summaries(monkeypatch), label="summary")
            io.send_control(_summary_command(reply_id, "t1"))  # duplicate: ignored
            await asyncio.sleep(0.05)
            assert _recorded_summary_count(monkeypatch) == 1
    asyncio.run(run())


def test_missing_summary_is_recorded_once_after_a_bounded_wait(monkeypatch):
    async def run():
        # ...a terminal reply with no summary...
        # finish_terminal_reply must record status="missing" exactly once.
        ...
    asyncio.run(run())
```

The test captures metrics via an `InMemoryMetricReader` installed with `telemetry.configure_telemetry(metric_reader=reader)`; `_recorded_summaries` reads `voice.playback.summaries` data points.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_turn_state.py -q`
Expected: FAIL with an assertion/timeout because no `playback.summary` branch or missing-data record exists.

- [ ] **Step 3: Implement**

Add `"playback_summary": True` to `ready_event`. Add the `playback.summary` branch in `receive_browser` next to `playback.progress` (validate with `playback_summary_from_command(command, generation=reply_generation)`; on `VoiceProtocolError` ignore and count). Implement `handle_playback_summary`: ignore when `reply is None`; ignore when `reply.summary_recorded`; when `summary.turn_id` is present and `reply.turn_id` is present and they differ, ignore; otherwise set fields and call `voice_playback_metrics.record_playback_summary(summary=summary, session_ref=session_ref(session_id))` once. In `finish_terminal_reply`, after the playback-ack wait, if the terminal reply has no `summary_recorded`, call `record_missing_summary(...)` once.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_voice_turn_state.py -q`
Expected: all tests pass, including the existing echo/ownership tests.

- [ ] **Step 5: Commit**

```bash
git add backend/app/deepgram_audio.py backend/tests/test_voice_turn_state.py
git commit -m "feat: record local playback summaries once and flag missing data"
```

---

### Task 10: Carrier send-to-mark timestamp and mark outcome

**Files:**
- Modify: `backend/app/carrier_media.py` (`_drain_mark`, `_send_mulaw`, `_confirm_playback_mark`, `_release_playback_mark`, `_await_playback_drain`, `send_json` `audio.interrupted`/`audio.completed`)
- Test: `backend/tests/test_carrier_media.py`

**Interfaces:**
- Consumes: the existing `_MarkSocket`/`_media_io` fixtures.
- Produces:
  ```python
  @dataclass(frozen=True)
  class _DrainMark:
      name: str
      playback_id: str | None
      event: asyncio.Event
      sent_at: float | None          # NEW: final-outbound send timestamp
      cleared: bool = False          # NEW: mark released by a clear, not a normal drain

  # TwilioMediaStreamIO gains:
  last_mark_outcome: str | None      # "drained" | "after_clear" | "timeout"
  last_send_to_mark_ms: float | None
  ```
  `_send_mulaw` records `self._last_outbound_at = time.monotonic()` on every chunk; the mark created in `audio.completed` stores `sent_at=self._last_outbound_at`. `_confirm_playback_mark` sets `last_mark_outcome="drained"` with `last_send_to_mark_ms=(now - sent_at)*1000`. `audio.interrupted` sets `cleared=True` and `last_mark_outcome="after_clear"` when it releases a pending mark. `_await_playback_drain` timeout sets `last_mark_outcome="timeout"`.

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_carrier_media.py` (using `_MarkSocket`/`_media_io`):

```python
def test_carrier_records_send_to_mark_for_a_normal_drain():
    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb4"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb4"})
        mark = socket.sent[-1]
        io._confirm_playback_mark(mark["mark"])
        assert io.last_mark_outcome == "drained"
        assert io.last_send_to_mark_ms is not None and io.last_send_to_mark_ms >= 0
    asyncio.run(run())


def test_carrier_marks_a_post_clear_release_as_after_clear():
    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        await io.send_json({"type": "audio.started", "playback_id": "pb5"})
        await io.send_bytes(b"\x00\x10" * 1600)
        await io.send_json({"type": "audio.completed", "playback_id": "pb5"})
        await io.send_json({"type": "audio.interrupted", "playback_id": "pb5"})
        assert io.last_mark_outcome == "after_clear"
        assert io._drain_mark is None
    asyncio.run(run())


def test_carrier_marks_a_drain_timeout(monkeypatch):
    async def run():
        socket = _MarkSocket()
        io = _media_io(socket)
        # ...audio.completed then no mark echo...
        await asyncio.wait_for(io._await_playback_drain(), timeout=2)
        assert io.last_mark_outcome == "timeout"
    asyncio.run(run())
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv\Scripts\python.exe -m pytest tests/test_carrier_media.py -q`
Expected: FAIL with `AttributeError: 'TwilioMediaStreamIO' object has no attribute 'last_mark_outcome'`.

- [ ] **Step 3: Implement**

Introduce `_DrainMark` and update every `self._drain_mark` access to the dataclass fields. Set `_last_outbound_at` in `_send_mulaw`; capture it as `sent_at` when the mark is created in `audio.completed`. In `_confirm_playback_mark`, on a matching name set `last_mark_outcome="drained"` and `last_send_to_mark_ms=(now - sent_at)*1000` when `sent_at` is not None, then set the event. In `send_json`'s `audio.interrupted` branch, before `_release_playback_mark`, mark the pending mark `cleared=True` and set `last_mark_outcome="after_clear"`; keep the existing clear/ack behavior. In `_await_playback_drain`, on `TimeoutError` set `last_mark_outcome="timeout"`. Do not change normal drain timing or the terminal ack.

- [ ] **Step 4: Run them to verify they pass**

Run: `.venv\Scripts\python.exe -m pytest tests/test_carrier_media.py -q`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/carrier_media.py backend/tests/test_carrier_media.py
git commit -m "feat: record carrier send-to-mark latency and mark outcome"
```

---

### Task 11: Carrier mark telemetry

**Files:**
- Modify: `backend/app/carrier_media.py` (call `voice_playback_metrics.record_carrier_mark` at each outcome; wrap the terminal drain in a `voice.carrier.playback` span)
- Test: `backend/tests/test_carrier_media.py`

**Interfaces:**
- Consumes: `voice_playback_metrics.record_carrier_mark`, `app.telemetry.span`.
- Produces: one `voice.carrier.marks{outcome}` count and one `voice.carrier.mark.duration` (seconds) per mark with `outcome ∈ {drained, after_clear, timeout}`; a `voice.carrier.playback` span with `playback_id` and `outcome`.

- [ ] **Step 1: Write the failing tests**

Add to `backend/tests/test_carrier_media.py`:

```python
def test_carrier_mark_records_outcome_counter_and_duration(monkeypatch):
    reader = InMemoryMetricReader()
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(service_name="oneone-api", environment="test", version="1",
                                  instance_id="pid-1", settings=get_settings(), metric_reader=reader)
    # ...drive audio.started/audio.completed + mark echo...
    metrics = _metrics_by_name(reader)
    marks = metrics["voice.carrier.marks"]
    assert ("outcome", "drained") in {tuple(sorted(p.attributes.items())) for p in marks.data_points}
    duration = metrics["voice.carrier.mark.duration"]
    assert duration.data_points[0].sum >= 0
```

where `_metrics_by_name(reader)` flattens `reader.get_metrics_data()`.

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv\Scripts\python.exe -m pytest tests/test_carrier_media.py -q`
Expected: FAIL with `KeyError: 'voice.carrier.marks'`.

- [ ] **Step 3: Implement**

Call `voice_playback_metrics.record_carrier_mark(outcome=..., send_to_mark_ms=..., playback_id=..., session_ref=session_ref(self.target.session_id))` in `_confirm_playback_mark` (drained), the interrupted branch (after_clear, only when a mark was pending), and the timeout path. Wrap `finish_playback`/`_await_playback_drain` in `with telemetry.span("voice.carrier.playback", playback_id=..., outcome=...)`. Never let a telemetry failure raise (the facade is already a safe no-op).

- [ ] **Step 4: Run it to verify it passes**

Run: `.venv\Scripts\python.exe -m pytest tests/test_carrier_media.py -q`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/carrier_media.py backend/tests/test_carrier_media.py
git commit -m "feat: emit carrier mark outcome and duration telemetry"
```

---

### Task 12: Backward-compat, adversarial, and regression slice

**Files:**
- Test: `backend/tests/test_playback.py`, `backend/tests/test_voice_delivery.py`, `tests/audio-client.test.mjs`
- Modify (only if a test exposes a gap): the corresponding source file from Tasks 1–11.

**Interfaces:**
- Consumes: everything produced above.
- Produces: proof of the acceptance conditions and no regressions.

- [ ] **Step 1: Write the failing/adversarial tests**

Add:

```python
# backend/tests/test_playback.py
def test_playback_summary_rejects_bool_and_nonfinite_numbers():
    for bad in ({"underruns": True}, {"sample_rate": True},
                {"first_render_ms": float("nan")}, {"engine_seconds": float("inf")}):
        with pytest.raises(VoiceProtocolError):
            playback_summary_from_command({**_SUMMARY, **bad}, generation=1)


# backend/tests/test_voice_delivery.py
def test_relay_summary_never_reassigns_a_stale_id_to_the_next_reply():
    # reply-1 completes; reply-2 starts; a late reply-1 summary must be dropped
    # (or attach to reply-1's still-known window) and never surface as reply-2.
    ...
```

```js
// tests/audio-client.test.mjs
test("a stale drain after the next beginReply never emits a second summary", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  const summaries = [];
  player.onSummary = (value) => summaries.push(value);
  await tick();
  player.beginReply("reply-1", "t1");
  player.play(chunk(480));
  player.finish();
  player.beginReply("reply-2", "t2");
  player.play(chunk(480));
  // A late drain for reply-1 must not emit a summary for reply-2.
  FakeAudioWorkletNode.instances[0].port.onmessage({
    data: { type: "progress", state: "drained", playbackId: "reply-1",
            playedSamples: 480, first: false, revision: 1 },
  });
  await tick();
  assert.equal(summaries.length, 0);
  player.close();
});
```

- [ ] **Step 2: Run the new tests to verify the intended failure or pass**

Run (from `backend`): `.venv\Scripts\python.exe -m pytest tests/test_playback.py tests/test_voice_delivery.py -q`
Run (repo root): `node --test tests/audio-client.test.mjs`
Expected: at least the adversarial stale-summary test fails before the guard is added; the bool/nonfinite protocol tests may already pass via `strict=True`.

- [ ] **Step 3: Fix only what the tests expose**

Ensure the summary path is gated on the reply's own playback id (never the current id) in `handleWorkletMessage`/`onended`, and that the gateway drops a stale id rather than mapping it to the active reply. Do not weaken the strict protocol validators to make a test pass.

- [ ] **Step 4: Run the full PR 3 regression slice**

Run (repo root):
```
node --test tests/audio-client.test.mjs
node --test tests/voice-playback.test.mjs
node --test tests/voice-timeline.test.mjs
node --test tests/voice-replay-loopback.test.mjs
node scripts/replay_voice.mjs --scenario all
```
Run (from `backend`):
```
.venv\Scripts\python.exe -m pytest tests/test_playback.py tests/test_voice_delivery.py tests/test_voice_turn_state.py tests/test_carrier_media.py -q
.venv\Scripts\python.exe -m pytest tests/test_voice_gateway_tracing.py tests/test_observability.py -q
```
Expected: every command exits 0 with all tests passing.

- [ ] **Step 5: Commit**

```bash
git add tests/audio-client.test.mjs backend/tests/test_playback.py backend/tests/test_voice_delivery.py src/lib/audio-client.ts backend/app/voice_gateway.py
git commit -m "test: guard stale summaries and close the pr3 regression slice"
```

---

## PR 3 acceptance

- **Injected post-TTS gap surfaces as a delivery failure.** `node --test tests/voice-replay-loopback.test.mjs` reports `underruns > 0` and non-zero inserted silence with no lost source samples (Task 6); the player exposes the same underrun count/duration in `diagnostics()` and in the summary (Tasks 1–3).
- **A valid interruption correlates to a clear/stop.** A manual stop emits `status:"stopped"` and never a drain summary (Task 3); the carrier records `mark_outcome="after_clear"` for a post-clear release and `"timeout"` when the mark never echoes (Task 10).
- **Stale playback is ignored.** Unknown/duplicate/stale ids are dropped at the gateway and in the local path; a late drain never emits a summary for the next reply (Tasks 8, 9, 12).
- **Ordinary speaker echo does not inflate the genuine interruption count.** The existing echo-suppression path is unchanged; summary/mark records are disjoint from `voice.interruptions{decision}` and never increment it (Tasks 9, 11).
- **Reports identify their timing source and coverage.** Every summary carries `timing_source` (`aligned` only with a stable measured offset, else `proxy`) and the carrier reports `send_to_mark_ms`/`mark_outcome`; absent summaries are recorded once as `status="missing"` (Tasks 1, 8, 9, 11).
- **Backward compatible.** Absent `audio.ready.playback_summary` disables the message for both older workers and older clients; `playback.progress` and the legacy `playback` ack are unchanged (Tasks 5, 7, 8, 9).
- **No browser content in telemetry.** Only enumerated values and bounded IDs cross the boundary; `allowed_attributes` filters the rest (Tasks 4, 5, 8, 9, 11).
