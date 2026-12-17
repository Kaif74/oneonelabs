// Player loading, fallback and feedback tests against a fake Web Audio graph.
// Run with: node --test tests/audio-client.test.mjs
//
// The resampler is a local test double of F's VoiceResampler contract; the
// production public/voice-resampler.js is owned by track F.

import assert from "node:assert/strict";
import test from "node:test";

globalThis.window = globalThis;

class FakeAudioContext {
  constructor() {
    this.sampleRate = 48000;
    this.state = "running";
    this.currentTime = 0;
    this.destination = { name: "destination" };
    this.sources = [];
    this.resumeCalls = 0;
    this.closed = false;
    this.workletUrl = undefined;
    this.audioWorklet = {
      addModule: (url) => {
        this.workletUrl = url;
        return FakeAudioContext.nextAddModule;
      },
    };
    FakeAudioContext.instances.push(this);
  }

  resume() {
    this.resumeCalls += 1;
    this.state = "running";
    return Promise.resolve();
  }

  close() {
    this.closed = true;
    return Promise.resolve();
  }

  createBuffer(_channels, length, rate) {
    return {
      duration: length / rate,
      length,
      rate,
      getChannelData: () => new Float32Array(length),
    };
  }

  createBufferSource() {
    const source = {
      buffer: null,
      connected: false,
      startedAt: null,
      onended: null,
      connect() {
        this.connected = true;
      },
      disconnect() {},
      start(at) {
        this.startedAt = at;
      },
      stop() {},
    };
    this.sources.push(source);
    return source;
  }
}
FakeAudioContext.instances = [];
FakeAudioContext.nextAddModule = Promise.resolve();

class FakeAudioWorkletNode {
  constructor(context, name, options) {
    this.context = context;
    this.name = name;
    this.options = options;
    this.messages = [];
    this.connected = false;
    this.onprocessorerror = null;
    this.port = {
      onmessage: null,
      close() {},
      postMessage: (message, transfer) => this.messages.push({ message, transfer }),
    };
    FakeAudioWorkletNode.instances.push(this);
  }

  connect() {
    this.connected = true;
  }

  disconnect() {
    this.connected = false;
  }
}
FakeAudioWorkletNode.instances = [];

globalThis.AudioContext = FakeAudioContext;
globalThis.AudioWorkletNode = FakeAudioWorkletNode;

const { createPcmPlayer, ResamplerBridge, buildPlaybackSummaryFrame } = await import(
  "../src/lib/audio-client.ts"
);

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const lastContext = () => FakeAudioContext.instances.at(-1);

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function chunk(samples) {
  return new Int16Array(samples).buffer;
}

test.beforeEach(() => {
  FakeAudioContext.instances = [];
  FakeAudioContext.nextAddModule = Promise.resolve();
  FakeAudioWorkletNode.instances = [];
});

test("worklet load starts immediately and preserves initial frames", async () => {
  const gate = deferred();
  FakeAudioContext.nextAddModule = gate.promise;
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  assert.equal(lastContext().workletUrl, "/voice-playback.js");

  player.beginReply("reply-1");
  const first = new Int16Array([1, 2, 3, 4]);
  const second = new Int16Array([5, 6, 7, 8]);
  player.play(first.buffer);
  player.play(second.buffer);
  // Frames are held, not dropped, while the module is still loading.
  assert.equal(FakeAudioWorkletNode.instances.length, 0);
  assert.equal(player.diagnostics().player, "pending");

  gate.resolve();
  await tick();
  assert.equal(player.diagnostics().player, "worklet");
  const node = FakeAudioWorkletNode.instances[0];
  assert.equal(node.name, "voice-playback");
  assert.equal(node.connected, true);
  const pcm = node.messages.filter((entry) => entry.message.type === "pcm");
  assert.equal(pcm.length, 2);
  assert.deepEqual(Array.from(new Int16Array(pcm[0].message.chunk)), [1, 2, 3, 4]);
  assert.deepEqual(Array.from(new Int16Array(pcm[1].message.chunk)), [5, 6, 7, 8]);
  player.close();
});

test("module failure falls back to the scheduled buffer player", async () => {
  FakeAudioContext.nextAddModule = Promise.reject(new Error("no worklet"));
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  player.beginReply("reply-1");
  player.play(chunk(480));
  await tick();
  assert.equal(player.diagnostics().player, "buffer");
  assert.equal(lastContext().sources.length, 1);
  assert.equal(lastContext().sources[0].connected, true);
  player.close();
});

test("late loading is bounded and the fallback is used", async () => {
  const gate = deferred();
  FakeAudioContext.nextAddModule = gate.promise;
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 20 });
  player.beginReply("reply-1");
  player.play(chunk(480));
  await delay(80);
  assert.equal(player.diagnostics().player, "buffer");
  assert.equal(lastContext().sources.length, 1);
  // A late resolution must not install a second player mid-reply.
  gate.resolve();
  await tick();
  assert.equal(player.diagnostics().player, "buffer");
  assert.equal(FakeAudioWorkletNode.instances.length, 0);
  player.close();
});

test("processor failure switches to the buffer player for later frames", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  await tick();
  player.beginReply("reply-1");
  player.play(chunk(480));
  const node = FakeAudioWorkletNode.instances[0];
  assert.ok(node);
  node.onprocessorerror();
  assert.equal(player.diagnostics().player, "buffer");
  player.play(chunk(480));
  assert.equal(lastContext().sources.length, 1);
  player.close();
});

test("beginReply posts the reply id and source rate", async () => {
  const player = createPcmPlayer(24000, { workletLoadBoundMs: 1000 });
  await tick();
  player.beginReply("reply-9");
  const node = FakeAudioWorkletNode.instances[0];
  assert.deepEqual(node.messages[0].message, {
    type: "begin",
    playbackId: "reply-9",
    sourceRate: 24000,
  });
  player.close();
});

test("worklet progress is forwarded and drained resolves the waiter", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  await tick();
  const progress = [];
  player.onProgress = (value) => progress.push(value);
  player.beginReply("reply-1");
  player.play(chunk(480));
  const node = FakeAudioWorkletNode.instances[0];
  node.port.onmessage({
    data: {
      type: "progress",
      state: "playing",
      playbackId: "reply-1",
      playedSamples: 160,
      first: true,
    },
  });
  assert.deepEqual(progress[0], {
    state: "playing",
    playbackId: "reply-1",
    playedSamples: 160,
    first: true,
  });
  const drained = player.drained();
  node.port.onmessage({
    data: {
      type: "progress",
      state: "drained",
      playbackId: "reply-1",
      playedSamples: 480,
      first: false,
    },
  });
  await drained;
  assert.equal(progress.at(-1).state, "drained");
  player.close();
});

test("stale drain acknowledgments are ignored", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  await tick();
  player.beginReply("reply-1");
  player.play(chunk(480));
  const node = FakeAudioWorkletNode.instances[0];
  const drained = player.drained();
  let settled = false;
  void drained.then(() => {
    settled = true;
  });
  node.port.onmessage({
    data: {
      type: "progress",
      state: "drained",
      playbackId: "old",
      playedSamples: 1,
      first: false,
      revision: 999,
    },
  });
  await tick();
  assert.equal(settled, false);
  node.port.onmessage({
    data: {
      type: "progress",
      state: "drained",
      playbackId: "reply-1",
      playedSamples: 480,
      first: false,
      revision: 1,
    },
  });
  await drained;
  assert.equal(settled, true);
  player.close();
});

test("tab suspension resumes the audio context", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  lastContext().state = "suspended";
  player.beginReply("reply-1");
  player.play(chunk(480));
  assert.ok(lastContext().resumeCalls >= 1);
  player.resume();
  assert.ok(lastContext().resumeCalls >= 2);
  player.close();
});

test("pending frames are bounded by duration and report overruns", async () => {
  FakeAudioContext.nextAddModule = new Promise(() => {});
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 100000 });
  const overruns = [];
  player.onOverrun = (value) => overruns.push(value);
  player.beginReply("reply-1");
  for (let index = 0; index < 40; index += 1) player.play(chunk(16000));
  assert.ok(overruns.length > 0);
  assert.ok(overruns.every((value) => value.queuedSeconds <= 2.001));
  player.close();
});

// --- resampler bridge (F's contract, exercised with a local double) ---

class HalfResampler {
  process(input, output, final) {
    const consumed = Math.ceil(input.length / 2);
    for (let index = 0; index < consumed; index += 1) output[index] = input[index] / 32768;
    return { consumed, written: consumed, drained: final && consumed === input.length };
  }

  reset() {}
}

class StingyResampler {
  process(input, output, final) {
    if (input.length < 10 && !final) return { consumed: 0, written: 0, drained: false };
    const consumed = Math.min(input.length, input.length < 10 ? input.length : 10);
    for (let index = 0; index < consumed; index += 1) output[index] = input[index] / 32768;
    return { consumed, written: consumed, drained: final && consumed === input.length };
  }

  reset() {}
}

test("ResamplerBridge consumes all input across repeated calls", () => {
  const bridge = new ResamplerBridge(HalfResampler, 16000, 48000);
  const output = bridge.push(new Int16Array(100).fill(1000));
  assert.equal(output.length, 100);
  assert.equal(bridge.flush(), undefined);
});

test("ResamplerBridge retains unconsumed input and flushes it", () => {
  const bridge = new ResamplerBridge(StingyResampler, 16000, 48000);
  assert.equal(bridge.push(new Int16Array(5)), undefined);
  const output = bridge.push(new Int16Array(20).fill(1000));
  assert.equal(output.length, 20);
  const tail = bridge.flush();
  assert.ok(tail);
  assert.equal(tail.length, 5);
});

test("worklet receives device-rate float when the resampler is available", async () => {
  const player = createPcmPlayer(16000, {
    workletLoadBoundMs: 1000,
    loadResampler: async () => HalfResampler,
  });
  await tick();
  player.beginReply("reply-1");
  player.play(chunk(480));
  const node = FakeAudioWorkletNode.instances[0];
  const floatFrames = node.messages.filter((entry) => entry.message.format === "f32");
  assert.equal(floatFrames.length, 1);
  assert.equal(floatFrames[0].message.rate, 48000);
  assert.equal(floatFrames[0].message.chunk.byteLength / 4, 480);
  player.finish();
  assert.ok(node.messages.some((entry) => entry.message.type === "finish"));
  player.close();
});

test("without a resampler the worklet resamples internally", async () => {
  const player = createPcmPlayer(16000, {
    workletLoadBoundMs: 1000,
    loadResampler: async () => null,
  });
  await tick();
  player.beginReply("reply-1");
  player.play(chunk(480));
  const node = FakeAudioWorkletNode.instances[0];
  const pcm16 = node.messages.filter(
    (entry) => entry.message.type === "pcm" && !entry.message.format
  );
  assert.equal(pcm16.length, 1);
  assert.equal(pcm16[0].message.rate, 16000);
  player.close();
});

// --- player diagnostics: clock offset, underruns, drain queue depth ---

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
  FakeAudioWorkletNode.instances[0].port.onmessage({
    data: { type: "progress", state: "playing", first: true, playbackId: "reply-1", renderTimeSeconds: 0.5 },
  });
  // The worklet owns the terminal drain; report it on the worklet port.
  FakeAudioWorkletNode.instances[0].port.onmessage({
    data: {
      type: "progress",
      state: "drained",
      playbackId: "reply-1",
      playedSamples: 480,
      first: false,
      revision: 1,
      queueDepthSamples: 0,
    },
  });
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

// --- one bounded playback summary per reply ---

test("a completed reply emits exactly one bounded playback summary", async () => {
  const player = createPcmPlayer(16000, { workletLoadBoundMs: 1000 });
  const summaries = [];
  player.onSummary = (value) => summaries.push(value);
  await tick();
  player.beginReply("reply-1", "t3");
  player.play(chunk(480));
  player.finish();
  FakeAudioWorkletNode.instances[0].port.onmessage({
    data: {
      type: "progress",
      state: "drained",
      playbackId: "reply-1",
      playedSamples: 480,
      first: false,
      revision: 1,
      queueDepthSamples: 0,
    },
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

// --- playback summary wire frame ---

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
    data: {
      type: "progress",
      state: "drained",
      playbackId: "reply-1",
      playedSamples: 480,
      first: false,
      revision: 1,
    },
  });
  await tick();
  assert.equal(summaries.length, 0);
  player.close();
});

test("a late resampler is adopted on the next reply, never midstream", async () => {
  const gate = deferred();
  const player = createPcmPlayer(16000, { loadResampler: () => gate.promise });
  await tick();
  const node = FakeAudioWorkletNode.instances[0];
  player.beginReply("first");
  player.play(chunk(320));
  gate.resolve(HalfResampler);
  await tick();
  player.play(chunk(320));
  assert.equal(player.diagnostics().resampling, "linear");
  player.stop();
  player.beginReply("next");
  player.play(chunk(320));
  assert.equal(player.diagnostics().resampling, "band-limited");
  const messages = node.messages.map((entry) => entry.message).filter((m) => m.type === "pcm");
  assert.deepEqual(messages.map((m) => m.format ?? "pcm16"), ["pcm16", "pcm16", "f32"]);
  player.close();
});

test("first render uses the current reply's rendered quantum, not enqueue or callback arrival", async () => {
  let wall = 1000, audioClock = 0;
  const player = createPcmPlayer(16000, { now: () => wall, audioClock: () => audioClock });
  const summaries = [];
  player.onSummary = (s) => summaries.push(s);
  await tick();
  const port = FakeAudioWorkletNode.instances[0].port;
  player.beginReply("next");
  wall += 10; audioClock += 0.010;
  player.play(chunk(1600));
  assert.equal(player.diagnostics().timingSource, "proxy");
  port.onmessage({ data: { type: "progress", state: "playing", first: true,
    playbackId: "stale", renderTimeSeconds: 0.01 } });
  assert.equal(player.diagnostics().timingSource, "proxy", "ignore stale progress");
  wall = 1140; audioClock = 0.14;
  port.onmessage({ data: { type: "progress", state: "playing", first: true,
    playbackId: "next", renderTimeSeconds: 0.08 } });
  player.finish();
  port.onmessage({ data: { type: "progress", state: "drained", playbackId: "next", revision: 1 } });
  assert.equal(summaries[0].firstRenderMs, 80);
  assert.equal(summaries[0].timingSource, "aligned");
  player.close();
});
