// Focused player tests. Run with: node --test tests/voice-playback.test.mjs
//
// The worklet is loaded into a vm sandbox that provides the AudioWorklet
// globals, then driven with A's delivery fixture (50 packets of 20 ms at
// 48 kHz, arrivals delayed from packet 16). Inserted silence is any zero
// output between the first and last audible sample.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const WORKLET = join(dirname(fileURLToPath(import.meta.url)), "..", "public", "voice-playback.js");
const SOURCE = readFileSync(WORKLET, "utf8");

function loadWorklet(deviceRate) {
  let captured = null;
  const messages = [];
  const sandbox = {
    sampleRate: deviceRate,
    currentTime: 0,
    AudioWorkletProcessor: class {
      constructor() {
        this.port = { postMessage: (message) => messages.push(message), onmessage: null };
      }
    },
    registerProcessor: (_name, cls) => {
      captured = cls;
    },
    Int16Array,
    Float32Array,
    Math,
    Number,
  };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox, { filename: "voice-playback.js" });
  return { proc: new captured(), messages };
}

// Deterministic non-zero source so any zero output sample is inserted silence.
function pcmPackets(count, samplesPerPacket, tagged = false) {
  return Array.from({ length: count }, (_, index) => {
    const samples = new Int16Array(samplesPerPacket);
    samples.fill(tagged ? 1000 + index : 2000);
    return { samples, format: "pcm16", rate: 48000 };
  });
}

function floatPackets(count, samplesPerPacket, marker) {
  return Array.from({ length: count }, () => {
    const samples = new Float32Array(samplesPerPacket);
    samples.fill(marker);
    return { samples, format: "f32", rate: 48000 };
  });
}

function measure(output, scale) {
  let first = -1;
  let last = -1;
  for (let index = 0; index < output.length; index += 1) {
    if (output[index] !== 0) {
      if (first < 0) first = index;
      last = index;
    }
  }
  let silence = 0;
  for (let index = first; index <= last; index += 1) if (output[index] === 0) silence += 1;
  // First genuinely audible sample (>1% full scale) marks first audio.
  let audible = -1;
  for (let index = 0; index < output.length; index += 1) {
    if (Math.abs(output[index]) > 0.01) {
      audible = index;
      break;
    }
  }
  return {
    silenceMs: +(silence * scale).toFixed(1),
    firstAudioMs: audible >= 0 ? +(audible * scale).toFixed(1) : null,
    lastAudioMs: last >= 0 ? +(last * scale).toFixed(1) : null,
  };
}

function runFixture(options = {}) {
  const {
    delayMs = 0,
    packetCount = 50,
    packetMs = 20,
    deviceRate = 48000,
    block = 128,
    drainMs = 4000,
    packets,
    sourceRate = 48000,
    stopAfterMs = null,
  } = options;
  const rate = packets?.[0]?.rate ?? sourceRate;
  const { proc, messages } = loadWorklet(deviceRate);
  const list = packets ?? pcmPackets(packetCount, (rate * packetMs) / 1000);
  proc.port.onmessage({ data: { type: "begin", playbackId: "reply-1", sourceRate } });

  let next = 0;
  let finished = false;
  let stopped = false;
  const output = [];
  const scale = 1000 / deviceRate;
  const endMs =
    (list.length * packetMs + delayMs + drainMs) / 1000;
  const blocks = Math.ceil((endMs * deviceRate) / block);

  for (let index = 0; index < blocks; index += 1) {
    const nowMs = index * block * scale;
    while (next < list.length) {
      const arrival = next * packetMs + (next >= 16 ? delayMs : 0);
      if (arrival > nowMs + 1e-9) break;
      const packet = list[next];
      proc.port.onmessage({
        data: {
          type: "pcm",
          chunk: packet.samples.buffer,
          rate: packet.rate,
          format: packet.format === "f32" ? "f32" : undefined,
          revision: next + 1,
          playbackId: "reply-1",
        },
      });
      next += 1;
    }
    if (next >= list.length && !finished) {
      proc.port.onmessage({ data: { type: "finish" } });
      finished = true;
    }
    if (stopAfterMs !== null && !stopped && nowMs >= stopAfterMs) {
      proc.port.onmessage({ data: { type: "stop" } });
      stopped = true;
    }
    const frame = new Float32Array(block);
    proc.process([], [[frame]]);
    for (const value of frame) output.push(value);
  }
  return { ...measure(output, scale), messages, output };
}

const silenceOf = (result) => result.silenceMs;

test("A fixture: stable delivery inserts no silence", () => {
  const result = runFixture({ delayMs: 0 });
  assert.equal(silenceOf(result), 0);
  assert.ok(result.firstAudioMs <= 70, `first audio ${result.firstAudioMs}ms`);
  assert.ok(result.firstAudioMs >= 40, `first audio ${result.firstAudioMs}ms`);
});

test("A fixture: the 50 ms offset has zero inserted gaps", () => {
  const result = runFixture({ delayMs: 50 });
  assert.equal(silenceOf(result), 0);
});

test("A fixture: longer stalls beat the recorded baseline", () => {
  // Recorded baseline (A): 70.7 / 92.0 / 121.3 / 172.0 ms of internal silence.
  const baseline = { 50: 70.7, 70: 92.0, 100: 121.3, 150: 172.0 };
  for (const delay of [70, 100, 150]) {
    const { silenceMs } = runFixture({ delayMs: delay });
    assert.ok(
      silenceMs < baseline[delay],
      `delay ${delay}: ${silenceMs}ms should beat baseline ${baseline[delay]}ms`
    );
    // The floor after a covered preroll is the delay minus ~60 ms of margin.
    assert.ok(silenceMs <= Math.max(0, delay - 60) + 15, `delay ${delay}: ${silenceMs}ms`);
  }
});

test("progress reports: one first render, ~100 ms spacing, one drain", () => {
  const { messages } = runFixture({ delayMs: 0 });
  const playing = messages.filter((m) => m.type === "progress" && m.state === "playing");
  const drained = messages.filter((m) => m.type === "progress" && m.state === "drained");
  assert.equal(playing.filter((m) => m.first).length, 1);
  assert.equal(drained.length, 1);
  // 1 s of audio: the first render plus roughly one report per 100 ms.
  assert.ok(playing.length >= 9 && playing.length <= 12, `playing reports ${playing.length}`);
  // 50 packets * 960 samples = 48000 source samples, all reported.
  assert.equal(drained[0].playedSamples, 48000);
  assert.equal(playing[0].playbackId, "reply-1");
  assert.ok(playing[0].playedSamples <= 1, `first played ${playing[0].playedSamples}`);
});

test("short greeting below the startup threshold still plays fully", () => {
  const packets = pcmPackets(2, 960); // 40 ms < 70 ms startup
  const result = runFixture({ packets });
  assert.equal(result.silenceMs, 0);
  const drained = result.messages.filter((m) => m.state === "drained");
  assert.equal(drained.length, 1);
  assert.equal(drained[0].playedSamples, 1920);
});

test("manual stop reports stopped and never drains", () => {
  const result = runFixture({ stopAfterMs: 300 });
  const stopped = result.messages.filter((m) => m.state === "stopped");
  const drained = result.messages.filter((m) => m.state === "drained");
  assert.equal(stopped.length, 1);
  assert.equal(drained.length, 0);
  assert.ok(stopped[0].playedSamples > 0);
});

test("fast synthesis plays every sample of a five-second reply", () => {
  const { proc, messages } = loadWorklet(48000);
  const send = (data) => proc.port.onmessage({ data });
  send({ type: "begin", playbackId: "burst" });
  for (const packet of pcmPackets(250, 960, true)) {
    send({ type: "pcm", chunk: packet.samples.buffer, rate: 48000 });
  }
  send({ type: "finish" });
  const output = new Float32Array(240000);
  proc.process([], [[output]]);
  assert.equal(output[0], 1000 / 32768);
  assert.equal(output.at(-1), 1249 / 32768);
  assert.equal(messages.find((event) => event.state === "drained").playedSamples, 240000);
});

test("queue overflow halts playback instead of dropping the opening words", () => {
  const { proc, messages } = loadWorklet(48000);
  const send = (data) => proc.port.onmessage({ data });
  send({ type: "begin", playbackId: "burst" });
  for (const packet of pcmPackets(800, 960)) {
    send({ type: "pcm", chunk: packet.samples.buffer, rate: 48000 });
  }
  const output = new Float32Array(128);
  proc.process([], [[output]]);
  assert.ok(output.every((sample) => sample === 0));
  assert.equal(messages.filter((event) => event.type === "overrun").length, 1);
});

test("a short completed reply drains before the next reply buffers", () => {
  const { proc, messages } = loadWorklet(48000);
  const send = (data) => proc.port.onmessage({ data });
  const packet = (value) => ({
    type: "pcm", chunk: new Int16Array(960).fill(value).buffer, rate: 48000,
  });
  send({ type: "begin", playbackId: "first" });
  send(packet(1024));
  send({ type: "finish" });
  send({ type: "begin", playbackId: "next" });
  send(packet(2048));
  const output = new Float32Array(2048);
  proc.process([], [[output]]);
  assert.ok(output.slice(0, 960).every((sample) => sample === 1024 / 32768));
  assert.ok(output.slice(960).every((sample) => sample === 0));
  assert.equal(messages.find((event) => event.state === "drained").playbackId, "first");
  send({ type: "finish" });
  proc.process([], [[output]]);
  assert.ok(output.slice(0, 960).every((sample) => sample === 2048 / 32768));
});

test("recovery fades the discontinuity instead of jumping", () => {
  const result = runFixture({ delayMs: 150 });
  const output = result.output;
  const firstAudible = output.findIndex((value) => Math.abs(value) > 0.01);
  assert.ok(firstAudible >= 0, "expected audible output");
  // Find the first long zero run after playback began: the delivery stall.
  let gapEnd = -1;
  let zeroRun = 0;
  for (let index = firstAudible + 1; index < output.length; index += 1) {
    if (output[index] === 0) zeroRun += 1;
    else {
      if (zeroRun > 300) {
        gapEnd = index;
        break;
      }
      zeroRun = 0;
    }
  }
  assert.ok(gapEnd > 0, "expected a stall gap");
  // The first recovered sample is faded from ~0 and ramps up over ~4 ms.
  assert.ok(Math.abs(output[gapEnd]) < 0.02, `resume jump ${output[gapEnd]}`);
  assert.ok(Math.abs(output[gapEnd + 191]) > Math.abs(output[gapEnd]) * 10);
});

test("end-of-input preserves the final syllable", () => {
  // Tag each packet so the tail marker is identifiable and ordering is checked.
  const packets = pcmPackets(50, 960, true);
  const result = runFixture({ packets });
  assert.equal(result.messages.find((m) => m.state === "drained")?.playedSamples, 48000);
  const output = result.output;
  let lastAudible = -1;
  for (let index = 0; index < output.length; index += 1) if (output[index] !== 0) lastAudible = index;
  assert.ok(lastAudible > 0);
  const tail = output.slice(Math.max(0, lastAudible - 1500), lastAudible + 1);
  const expected = 1000 + 49;
  assert.ok(tail.some((value) => Math.round(value * 32768) === expected), "final packet rendered");
});

test("device-rate float chunks report source samples", () => {
  // F's resampler runs on the main thread; the worklet just plays device-rate
  // float. A 1 s 16 kHz reply arrives as 3 s of 48 kHz float.
  const packets = floatPackets(3, 48000, 0.25).map((packet) => ({
    ...packet,
    rate: 48000,
  }));
  const result = runFixture({
    packets,
    packetMs: 1000,
    sourceRate: 16000,
    deviceRate: 48000,
  });
  const drained = result.messages.find((m) => m.state === "drained");
  assert.ok(drained);
  // 3 s of device-rate audio at 16 kHz source == 48000 source samples.
  assert.ok(Math.abs(drained.playedSamples - 48000) <= 2, `played ${drained.playedSamples}`);
});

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

for (const deviceRate of [44100, 48000]) {
  const packets = pcmPackets(50, 320).map((p) => ({ ...p, rate: 16000 }));
  test(`16 kHz PCM on ${deviceRate} Hz: starts like device-rate floats and preserves the tail`, () => {
    const pcm = runFixture({ packets, sourceRate: 16000, deviceRate });
    const floats = floatPackets(50, deviceRate / 50, 0.25).map((p) => ({ ...p, rate: deviceRate }));
    const control = runFixture({ packets: floats, sourceRate: 16000, deviceRate });
    assert.ok(Math.abs(pcm.firstAudioMs - control.firstAudioMs) < 3,
      `PCM ${pcm.firstAudioMs} ms vs device-rate ${control.firstAudioMs} ms`);
    assert.equal(pcm.silenceMs, 0);
    assert.equal(pcm.messages.find((m) => m.state === "drained")?.playedSamples, 16000);
  });

  test(`16 kHz PCM on ${deviceRate} Hz: delivery gaps are counted for exactly the silence rendered, including interpolation residue`, () => {
    const result = runFixture({ packets, delayMs: 300, sourceRate: 16000, deviceRate });
    const stalls = result.messages.filter((m) => m.type === "underrun");
    assert.ok(result.silenceMs > 100, "gap must be audible in this fixture");
    const from = result.output.findIndex((x) => x !== 0);
    const to = result.output.findLastIndex((x) => x !== 0);
    let gaps = 0;
    for (let i = from + 1; i <= to; i++)
      if (!result.output[i] && result.output[i - 1]) gaps++;
    assert.ok(gaps > 0);
    assert.equal(stalls.length, gaps, "one report per actual internal gap");
    // Recovery fade starts with a single zero. Counters should otherwise
    // account for every unrenderable device frame, including partial quanta.
    const reportedMs = stalls.reduce((sum, e) => sum + e.underrunMs, 0);
    assert.ok(Math.abs(reportedMs - result.silenceMs) < 0.06 + gaps * 1000 / deviceRate);
    assert.ok(stalls.every((e) => e.playbackId === "reply-1"));
  });
}

test("future replies do not satisfy the current reply's startup duration", () => {
  const { proc, messages } = loadWorklet(48000);
  const send = (data) => proc.port.onmessage({ data });
  send({ type: "begin", playbackId: "first", sourceRate: 16000 });
  send({ type: "pcm", chunk: new Int16Array(320).fill(1000).buffer, rate: 16000 });
  send({ type: "begin", playbackId: "next", sourceRate: 16000 });
  send({ type: "pcm", chunk: new Int16Array(3200).fill(5000).buffer, rate: 16000 });
  const out = new Float32Array(128);
  proc.process([], [[out]]);
  assert.ok(out.every((s) => s === 0));
  assert.ok(!messages.some((m) => m.type === "underrun" || m.first));
  // Preemption drops both the active and prequeued reply; stale in-flight
  // packets cannot play until a fresh begin.
  send({ type: "stop" });
  send({ type: "pcm", chunk: new Int16Array(3200).fill(5000).buffer, rate: 16000 });
  proc.process([], [[out]]);
  assert.ok(out.every((s) => s === 0));
  send({ type: "begin", playbackId: "new", sourceRate: 16000 });
  send({ type: "pcm", chunk: new Int16Array(1280).fill(-2000).buffer, rate: 16000 });
  send({ type: "finish" });
  const frames = new Float32Array(4000);
  proc.process([], [[frames]]);
  assert.ok(frames.some((s) => s < 0));
  assert.ok(frames.every((s) => s <= 0), "no stale positive samples");
  assert.equal(messages.find((m) => m.state === "drained")?.playbackId, "new");
});

test("stop during an interpolation stall accounts for the gap exactly once", () => {
  const { proc, messages } = loadWorklet(48000);
  const send = (data) => proc.port.onmessage({ data });
  send({ type: "begin", playbackId: "a", sourceRate: 16000 });
  send({ type: "pcm", chunk: new Int16Array(1280).fill(4096).buffer, rate: 16000 });
  const samples = new Float32Array(4800);
  proc.process([], [[samples]]);
  send({ type: "stop" });
  proc.process([], [[new Float32Array(480)]]);
  send({ type: "stop" });
  const stalls = messages.filter((m) => m.type === "underrun");
  assert.equal(stalls.length, 1);
  assert.ok(Math.abs(stalls[0].underrunMs - samples.filter((s) => !s).length / 48) < 0.001);
  assert.equal(messages.filter((m) => m.state === "stopped").length, 1);
});
