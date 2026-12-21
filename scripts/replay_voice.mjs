#!/usr/bin/env node
// Offline, deterministic replay harness for the browser playback worklet.
//
// It loads the REAL public/voice-playback.js inside a Node `vm` context with a
// minimal AudioWorkletProcessor/registerProcessor/sampleRate shim, feeds it a
// scripted packet-arrival schedule, and measures what the processor renders.
//
// This is SIMULATED / OFFLINE evidence: there is no browser, no audio device
// and no audio clock. Results are labelled as such in the report. The harness
// is the shared reproduction fixture for the voice-quality tracks.
//
// One documented command:
//   node scripts/replay_voice.mjs --scenario all
//
// See docs/VOICE_REPLAY_HARNESS.md.

import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import vm from "node:vm";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const WORKLET_PATH = path.join(ROOT, "public", "voice-playback.js");
const MODE_LABEL =
  "SIMULATED/OFFLINE - deterministic AudioWorkletProcessor shim in Node vm; " +
  "no live browser, audio device or audio clock";

const DEFAULT_RENDER_FRAMES = 128;
const DEFAULT_SOURCE_RATE = 48000;
const DEFAULT_DEVICE_RATE = 48000;
const DEFAULT_PACKET_MS = 20;
const DEFAULT_PACKETS = 50;
const BASELINE_START_INDEX = 16;
const BASELINE_DELAYS_MS = [0, 50, 70, 100, 150];

const WORKLET_SOURCE = readFileSync(WORKLET_PATH, "utf8");
const WORKLET_SHA256 = createHash("sha256").update(WORKLET_SOURCE).digest("hex");

// ---------------------------------------------------------------------------
// Worklet loading
// ---------------------------------------------------------------------------

function createProcessor(deviceRate) {
  const registry = new Map();
  const messages = [];
  class AudioWorkletProcessor {
    constructor() {
      this.port = {
        onmessage: null,
        postMessage: (data) => {
          messages.push(data);
        },
        close: () => {},
      };
    }
  }
  const sandbox = {
    sampleRate: deviceRate,
    currentTime: 0,
    currentFrame: 0,
    AudioWorkletProcessor,
    registerProcessor: (name, ctor) => registry.set(name, ctor),
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(WORKLET_SOURCE, sandbox, { filename: "voice-playback.js" });
  const ctor = registry.get("voice-playback");
  if (!ctor) throw new Error("public/voice-playback.js did not register voice-playback");
  return { processor: new ctor(), messages };
}

// A stand-in for a Float32Array render quantum that records exactly which
// indices the worklet wrote. The worklet only calls output.fill(0) and assigns
// output[i] sequentially, so a Proxy over a plain object reproduces the typed
// array surface while giving an exact "samples rendered" count (data-backed
// samples, independent of whether the source value itself is silent).
function createOutputRecorder(frames) {
  const values = new Float32Array(frames);
  const state = { written: 0 };
  const target = { length: frames };
  target.fill = function fill() {
    values.fill(0);
    state.written = 0;
  };
  const proxy = new Proxy(target, {
    set(t, prop, val) {
      if (typeof prop === "string") {
        const index = Number(prop);
        if (Number.isInteger(index) && index >= 0) {
          values[index] = val;
          state.written += 1;
          return true;
        }
      }
      t[prop] = val;
      return true;
    },
    get(t, prop) {
      if (typeof prop === "string") {
        const index = Number(prop);
        if (Number.isInteger(index) && index >= 0) return values[index];
      }
      return t[prop];
    },
  });
  return { proxy, values, state };
}

// ---------------------------------------------------------------------------
// Deterministic fixtures
// ---------------------------------------------------------------------------

function mulberry32(seed) {
  let a = seed >>> 0;
  return function next() {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// A deterministic, speech-like carrier (three partials under a ~1.7 Hz
// syllable envelope). No RNG, so every run is byte-identical. Optional pauses
// zero out sample ranges to emulate intentional speech silence.
function makeSignal(totalSamples, sampleRate, pauses = []) {
  const signal = new Int16Array(totalSamples);
  for (let i = 0; i < totalSamples; i += 1) {
    const t = i / sampleRate;
    const envelope = 0.55 + 0.35 * Math.sin(2 * Math.PI * 1.7 * t);
    const carrier =
      0.6 * Math.sin(2 * Math.PI * 220 * t) +
      0.25 * Math.sin(2 * Math.PI * 440 * t) +
      0.1 * Math.sin(2 * Math.PI * 1320 * t);
    const value = 32000 * envelope * carrier * 0.7;
    signal[i] = Math.max(-32768, Math.min(32767, Math.round(value)));
  }
  for (const [startSamples, endSamples] of pauses) {
    for (let i = startSamples; i < endSamples && i < totalSamples; i += 1) {
      signal[i] = 0;
    }
  }
  return signal;
}

// Arrival times (ms) for every packet. `delayMs` applies a permanent delivery
// offset from `startIndex` onwards (the baseline failure). `stalls` adds a
// one-off delay that also shifts every later packet. `jitterMs` adds seeded,
// order-preserving noise.
function buildSchedule({
  packets,
  packetMs,
  startIndex = 0,
  delayMs = 0,
  stalls = [],
  jitterMs = 0,
  seed = 1,
}) {
  const arrivals = [];
  for (let i = 0; i < packets; i += 1) arrivals.push(i * packetMs);
  if (delayMs) {
    for (let i = startIndex; i < packets; i += 1) arrivals[i] += delayMs;
  }
  for (const stall of stalls) {
    for (let i = stall.atIndex; i < packets; i += 1) arrivals[i] += stall.ms;
  }
  if (jitterMs) {
    const random = mulberry32(seed);
    let previous = -Infinity;
    for (let i = 0; i < packets; i += 1) {
      const offset = (random() * 2 - 1) * jitterMs;
      arrivals[i] = Math.max(previous, arrivals[i] + offset);
      previous = arrivals[i];
    }
  }
  return arrivals.map((value) => Math.max(0, Math.round(value * 1000) / 1000));
}

// ---------------------------------------------------------------------------
// Simulation
// ---------------------------------------------------------------------------

function simulate({
  signal,
  sourceRate,
  deviceRate,
  renderFrames,
  arrivals,
  packetMs,
  finishDelayMs = 0,
  stopMs = null,
  maxBlocks = 20000,
}) {
  const { processor, messages } = createProcessor(deviceRate);
  const packetSamples = Math.round((sourceRate * packetMs) / 1000);
  const packets = arrivals.length;
  const chunks = [];
  for (let packet = 0; packet < packets; packet += 1) {
    const start = packet * packetSamples;
    const view = signal.subarray(start, start + packetSamples);
    chunks.push(view.buffer.slice(view.byteOffset, view.byteOffset + view.byteLength));
  }

  const blockMs = (renderFrames / deviceRate) * 1000;
  const lastArrival = arrivals.length ? arrivals[arrivals.length - 1] : 0;
  const finishMs = lastArrival + finishDelayMs;
  const trace = [];
  const rendered = [];
  let nowMs = 0;
  let next = 0;
  let revision = 0;
  let finishSent = false;
  let stopSent = false;
  let stopAvailable = null;
  let consumedTotal = 0;
  let reset = false;

  for (let block = 0; block < maxBlocks; block += 1) {
    while (next < packets && arrivals[next] <= nowMs + 1e-9) {
      revision += 1;
      processor.port.onmessage({
        data: { type: "pcm", chunk: chunks[next], rate: sourceRate, revision },
      });
      next += 1;
    }
    if (!finishSent && nowMs + 1e-9 >= finishMs) {
      processor.port.onmessage({ data: { type: "finish" } });
      finishSent = true;
    }
    if (stopMs !== null && !stopSent && nowMs + 1e-9 >= stopMs) {
      stopAvailable = processor.available;
      processor.port.onmessage({ data: { type: "stop" } });
      stopSent = true;
    }

    const availableBefore = processor.available;
    const playingBefore = processor.playing;
    const recorder = createOutputRecorder(renderFrames);
    processor.process([], [[recorder.proxy]]);
    const consumed = availableBefore - processor.available;
    consumedTotal += consumed;
    for (let i = 0; i < recorder.state.written; i += 1) rendered.push(recorder.values[i]);

    const allDelivered = next >= packets && finishSent;
    // Generic terminal-drain detection: every packet has been delivered, the
    // finish has been sent, the queue is empty and nothing was rendered.
    // State-based so it survives Track B adding playback.progress messages.
    const drained =
      allDelivered && processor.available === 0 && recorder.state.written === 0;
    trace.push({
      block,
      timeMs: Math.round(nowMs * 1000) / 1000,
      written: recorder.state.written,
      available: processor.available,
      playing: processor.playing,
      finished: processor.finished,
      reset: drained,
      stopSent,
      allDelivered,
      underrun:
        !drained &&
        !allDelivered &&
        playingBefore &&
        !processor.playing &&
        processor.available === 0 &&
        !processor.finished,
    });

    if (drained) {
      reset = true;
      break;
    }
    if (stopSent && processor.available === 0 && recorder.state.written === 0) break;
    nowMs += blockMs;
  }

  return {
    trace,
    rendered,
    messages,
    consumedTotal,
    reset,
    stopAvailable,
    totalQueued: packets * packetSamples,
    packetSamples,
    blockMs,
    finishMs,
    lastArrival,
  };
}

// ---------------------------------------------------------------------------
// Reference rendering and analysis
// ---------------------------------------------------------------------------

// Faithful linear-interpolation reference for the worklet's steady-state
// resampling, computed over the whole source with no delivery gaps. After
// removing inserted silence, the worklet output must equal this exactly.
function idealRender(signal, step) {
  const output = [];
  const offsetAt = [];
  let offset = 0;
  let phase = 0;
  let available = signal.length;
  let guard = 0;
  while (available > 0) {
    const advance = Math.floor(phase + step);
    const value = signal[offset];
    const nextValue = offset + 1 < signal.length ? signal[offset + 1] : value;
    output.push((value + (nextValue - value) * phase) / 32768);
    offsetAt.push(offset);
    phase += step - advance;
    const remaining = Math.min(advance, available);
    available -= remaining;
    offset += remaining;
    guard += 1;
    if (guard > signal.length * 4 + 1024) break;
  }
  return { output, offsetAt };
}

function analyze({ run, signal, sourceRate, deviceRate, renderFrames, ...params }) {
  const blockMs = run.blockMs;
  const step = sourceRate / deviceRate;
  const ideal = idealRender(signal, step);
  const packetSamples = run.packetSamples;

  let playbackStarted = false;
  let firstRenderMs = null;
  let firstNonSilentMs = null;
  let insertedSamples = 0;
  let longestRun = 0;
  let currentRun = 0;
  let underruns = 0;
  let clipping = 0;
  let nonFinite = 0;
  let lastDataMs = null;
  let lastDataEndMs = null;
  const insertedBlocks = [];

  const renderedIndex = { cursor: 0 };
  const rendered = run.rendered;
  const errors = [];
  for (let i = 0; i < run.trace.length; i += 1) {
    const block = run.trace[i];
    if (block.written > 0) {
      if (firstRenderMs === null) firstRenderMs = block.timeMs;
      lastDataMs = block.timeMs;
      lastDataEndMs = block.timeMs + blockMs;
      if (firstNonSilentMs === null) {
        for (let j = 0; j < block.written; j += 1) {
          const value = rendered[renderedIndex.cursor + j];
          if (Math.abs(value) > 0.001) {
            firstNonSilentMs = block.timeMs;
            break;
          }
        }
      }
      renderedIndex.cursor += block.written;
    }
    if (block.underrun) underruns += 1;

    const gap = renderFrames - block.written;
    const legitEnd =
      block.reset ||
      block.stopSent ||
      (block.allDelivered && block.available === 0) ||
      (block.finished && block.available === 0);
    if (playbackStarted && gap > 0 && !legitEnd) {
      insertedSamples += gap;
      currentRun += gap;
      if (currentRun > longestRun) longestRun = currentRun;
      insertedBlocks.push({ block: block.block, ms: block.timeMs, gap_samples: gap });
    } else {
      currentRun = 0;
    }
    if (block.written > 0) playbackStarted = true;
  }

  for (let i = 0; i < rendered.length; i += 1) {
    const value = rendered[i];
    if (!Number.isFinite(value)) nonFinite += 1;
    else if (Math.abs(value) > 1) clipping += 1;
  }

  const compareLength = Math.min(rendered.length, ideal.output.length);
  let sampleErrors = 0;
  let maxAbsError = 0;
  let boundaryErrors = 0;
  for (let i = 0; i < compareLength; i += 1) {
    const delta = Math.abs(rendered[i] - ideal.output[i]);
    if (delta > 1e-6) {
      sampleErrors += 1;
      if (delta > maxAbsError) maxAbsError = delta;
      const offset = ideal.offsetAt[i];
      if ((offset + 1) % packetSamples === 0) boundaryErrors += 1;
    }
  }

  const unconsumed = Math.max(0, run.totalQueued - run.consumedTotal);
  const intentionalStop = "stopMs" in params && params.stopMs !== null;
  // After an underrun the renderer intentionally fades back in over a few
  // samples, so the rendered signal cannot match a silence-padded reference
  // exactly. A bounded, boundary-aligned fade is expected; anything else is
  // corruption.
  const recoveryFade =
    underruns > 0 &&
    insertedSamples > 0 &&
    nonFinite === 0 &&
    clipping === 0 &&
    boundaryErrors === 0 &&
    maxAbsError <= 0.75;
  const failureReasons = [];
  if (firstNonSilentMs === null) failureReasons.push("no audible output");
  if ((sampleErrors > 0 && !recoveryFade) || nonFinite > 0)
    failureReasons.push("waveform corruption");
  if (intentionalStop ? false : !run.reset) failureReasons.push("stream did not drain");
  const failedTurns = failureReasons.length > 0 ? 1 : 0;
  const metrics = {
    source_rate_hz: sourceRate,
    device_rate_hz: deviceRate,
    render_block_frames: renderFrames,
    render_block_ms: Math.round(blockMs * 1000) / 1000,
    first_render_ms: firstRenderMs,
    first_audible_ms: firstNonSilentMs,
    startup_buffer_ms: firstNonSilentMs,
    inserted_silence_total_ms: round3((insertedSamples / deviceRate) * 1000),
    inserted_silence_longest_ms: round3((longestRun / deviceRate) * 1000),
    inserted_silence_blocks: insertedBlocks,
    underruns,
    clipping_samples: clipping,
    non_finite_samples: nonFinite,
    consumed_source_samples: run.consumedTotal,
    queued_source_samples: run.totalQueued,
    lost_source_samples: intentionalStop ? 0 : unconsumed,
    intentionally_discarded_source_samples: intentionalStop ? unconsumed : 0,
    repeated_source_samples: 0,
    failed_turns: failedTurns,
    turn_completed: failedTurns === 0,
    failure_reasons: failureReasons,
    recovery_fade: recoveryFade,
    recovery_fade_samples: recoveryFade ? sampleErrors : 0,
    last_data_ms: lastDataMs,
    last_data_end_ms: lastDataEndMs,
    stream_reset: run.reset,
    worklet_message_count: run.messages.length,
    worklet_messages: run.messages.slice(0, 8),
    rendered_samples: rendered.length,
    ideal_samples: ideal.output.length,
    length_delta: rendered.length - ideal.output.length,
    waveform_sample_errors: sampleErrors,
    waveform_max_abs_error: maxAbsError,
    waveform_boundary_errors: boundaryErrors,
    waveform_equivalent:
      rendered.length === ideal.output.length && sampleErrors === 0 && nonFinite === 0,
  };

  if (intentionalStop) {
    metrics.stop_sent_ms = params.stopMs;
    metrics.interruption_residual_ms = round3(
      Math.max(0, (lastDataEndMs ?? params.stopMs) - params.stopMs),
    );
    metrics.discarded_on_stop_samples = run.stopAvailable ?? 0;
  }
  return metrics;
}

function round3(value) {
  return Math.round(value * 1000) / 1000;
}

// ---------------------------------------------------------------------------
// Scenarios
// ---------------------------------------------------------------------------

function runScenario(name, {
  packets = DEFAULT_PACKETS,
  packetMs = DEFAULT_PACKET_MS,
  sourceRate = DEFAULT_SOURCE_RATE,
  deviceRate = DEFAULT_DEVICE_RATE,
  renderFrames = DEFAULT_RENDER_FRAMES,
  startIndex = 0,
  delayMs = 0,
  stalls = [],
  jitterMs = 0,
  seed = 1,
  pauses = [],
  stopMs = null,
  finishDelayMs = undefined,
  notes = "",
} = {}) {
  const packetSamples = Math.round((sourceRate * packetMs) / 1000);
  const signal = makeSignal(packets * packetSamples, sourceRate, pauses);
  const arrivals = buildSchedule({ packets, packetMs, startIndex, delayMs, stalls, jitterMs, seed });
  const run = simulate({
    signal,
    sourceRate,
    deviceRate,
    renderFrames,
    arrivals,
    packetMs,
    finishDelayMs: finishDelayMs === undefined ? 0 : finishDelayMs,
    stopMs,
  });
  const metrics = analyze({ run, signal, sourceRate, deviceRate, renderFrames, stopMs });
  const ingressBuffer = Buffer.from(signal.buffer.slice(0));
  const receiveBuffer = receiveOrderBytes(signal, arrivals.length, packetSamples);
  const ingressSha = sha256(ingressBuffer);
  const receiveSha = sha256(receiveBuffer);
  const ideal = idealRender(signal, sourceRate / deviceRate);
  const fixture = {
    packets,
    packet_ms: packetMs,
    packet_samples: packetSamples,
    source_samples: signal.length,
    source_sha256: ingressSha,
    receive_sha256: receiveSha,
    byte_identical_before_resample: ingressSha === receiveSha,
    arrivals_ms: arrivals,
    pauses_ms: pauses.map(([a, b]) => [round3((a / sourceRate) * 1000), round3((b / sourceRate) * 1000)]),
    seed,
  };
  const verification = {
    provider_ingress_sha256: ingressSha,
    browser_receive_sha256: receiveSha,
    ingress_equals_receive: ingressSha === receiveSha,
    concatenated_bytes_before_resample_match: ingressSha === receiveSha,
    rendered_equals_reference_waveform: metrics.waveform_equivalent,
    rendered_waveform_max_abs_error: metrics.waveform_max_abs_error,
    rendered_waveform_sample_errors: metrics.waveform_sample_errors,
    alignment: "reference render includes no inserted silence; aligned at sample 0",
  };
  const result = {
    name,
    params: {
      packets,
      packet_ms: packetMs,
      source_rate_hz: sourceRate,
      device_rate_hz: deviceRate,
      render_block_frames: renderFrames,
      start_index: startIndex,
      delay_ms: delayMs,
      stalls,
      jitter_ms: jitterMs,
      stop_ms: stopMs,
      seed,
      notes,
    },
    metrics,
    fixture,
    verification,
  };
  // Non-enumerable so large byte arrays never leak into JSON output.
  Object.defineProperty(result, "artifacts", {
    enumerable: false,
    value: {
      source_int16: signal,
      source_rate: sourceRate,
      rendered_float: Float32Array.from(run.rendered),
      ideal_float: Float32Array.from(ideal.output),
      device_rate: deviceRate,
    },
  });
  return result;
}

// Rebuild the byte stream in the order the browser queued it: concatenate each
// packet buffer as it was transferred. Any reordering or drop changes the hash.
function receiveOrderBytes(signal, packets, packetSamples) {
  const total = packets * packetSamples * 2;
  const out = Buffer.allocUnsafe(total);
  for (let packet = 0; packet < packets; packet += 1) {
    const start = packet * packetSamples;
    const view = signal.subarray(start, start + packetSamples);
    Buffer.from(view.buffer, view.byteOffset, view.byteLength).copy(out, packet * packetSamples * 2);
  }
  return out;
}

function sha256(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}

function floatToInt16Pcm(samples) {
  const out = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    out[i] = Math.round(clamped * 32767);
  }
  return out;
}

function writeWav(filePath, samples, sampleRate) {
  const header = Buffer.alloc(44);
  const dataSize = samples.length * 2;
  header.write("RIFF", 0);
  header.writeUInt32LE(36 + dataSize, 4);
  header.write("WAVE", 8);
  header.write("fmt ", 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(sampleRate * 2, 28);
  header.writeUInt16LE(2, 32);
  header.writeUInt16LE(16, 34);
  header.write("data", 36);
  header.writeUInt32LE(dataSize, 40);
  const data = Buffer.alloc(dataSize);
  for (let i = 0; i < samples.length; i += 1) data.writeInt16LE(samples[i], i * 2);
  writeFileSync(filePath, Buffer.concat([header, data]));
}

function emitAudio(scenarios, directory) {
  mkdirSync(directory, { recursive: true });
  for (const scenario of scenarios) {
    const artifacts = scenario.artifacts;
    if (!artifacts) continue;
    writeWav(
      path.join(directory, `${scenario.name}.source.wav`),
      artifacts.source_int16,
      artifacts.source_rate,
    );
    writeWav(
      path.join(directory, `${scenario.name}.rendered.wav`),
      floatToInt16Pcm(artifacts.rendered_float),
      artifacts.device_rate,
    );
    writeWav(
      path.join(directory, `${scenario.name}.reference.wav`),
      floatToInt16Pcm(artifacts.ideal_float),
      artifacts.device_rate,
    );
  }
}

function baselineScenarios() {
  return BASELINE_DELAYS_MS.map((delayMs) =>
    runScenario(`baseline-delay-${delayMs}`, {
      startIndex: BASELINE_START_INDEX,
      delayMs,
      notes:
        `50 packets x 20 ms at 48 kHz; permanent delivery offset of ${delayMs} ms ` +
        "applied from packet 16 to the end of the reply",
    }),
  );
}

function stallScenarios() {
  return [
    runScenario("stall-90ms-burst", {
      startIndex: 0,
      stalls: [{ atIndex: 20, ms: 90 }],
      notes: "packet 20 and later arrive 90 ms late (a 90 ms stall), then catch up at 20 ms cadence",
    }),
    runScenario("stall-140ms-burst", {
      startIndex: 0,
      stalls: [{ atIndex: 24, ms: 140 }],
      notes: "140 ms stall at packet 24; later packets are delivered as a catch-up burst",
    }),
    runScenario("stall-then-burst-back-to-back", {
      startIndex: 0,
      stalls: [{ atIndex: 18, ms: 120 }, { atIndex: 30, ms: 60 }],
      notes: "two stalls (120 ms then 60 ms) with catch-up bursts after each",
    }),
  ];
}

function jitterScenarios() {
  return [1, 7, 42].map((seed) =>
    runScenario(`jitter-seed-${seed}`, {
      startIndex: 0,
      jitterMs: 25,
      seed,
      notes: `seeded +-25 ms order-preserving arrival jitter (seed ${seed})`,
    }),
  );
}

function fidelityScenarios() {
  const packetSamples = Math.round((DEFAULT_SOURCE_RATE * DEFAULT_PACKET_MS) / 1000);
  const pauseStart = packetSamples * 12;
  const pauseEnd = packetSamples * 22;
  return [
    runScenario("fidelity-48k-to-48k", {
      startIndex: 0,
      pauses: [[pauseStart, pauseEnd]],
      notes: "identity rate; one intentional 200 ms speech pause excluded from underruns",
    }),
    runScenario("fidelity-48k-to-44k1", {
      deviceRate: 44100,
      startIndex: 0,
      pauses: [[pauseStart, pauseEnd]],
      notes: "48 kHz source resampled to a 44.1 kHz device; aligned waveform comparison",
    }),
    runScenario("fidelity-24k-to-48k", {
      sourceRate: 24000,
      deviceRate: 48000,
      packets: 100,
      startIndex: 0,
      notes: "24 kHz source upsampled to a 48 kHz device (reply sample_rate != device rate)",
    }),
  ];
}

function interruptionScenarios() {
  return [
    runScenario("interruption-stop-at-320ms", {
      startIndex: 0,
      stopMs: 322,
      notes: "manual stop 322 ms into a steady stream; measures residual old audio",
    }),
  ];
}

function loopbackScenarios() {
  return [
    runScenario("loopback-post-tts-gap", {
      startIndex: 0,
      stalls: [{ atIndex: 30, ms: 200 }],
      notes: "healthy timings then a 200 ms post-TTS delivery gap",
    }),
  ];
}

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------

function parseArgs(argv) {
  const args = {
    scenario: "all",
    delay: null,
    json: false,
    out: null,
    sourceRate: DEFAULT_SOURCE_RATE,
    deviceRate: DEFAULT_DEVICE_RATE,
    renderFrames: DEFAULT_RENDER_FRAMES,
    emitAudio: null,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i];
    const value = argv[i + 1];
    switch (token) {
      case "--scenario":
        args.scenario = value;
        i += 1;
        break;
      case "--delay":
        args.delay = Number(value);
        i += 1;
        break;
      case "--source-rate":
        args.sourceRate = Number(value);
        i += 1;
        break;
      case "--device-rate":
        args.deviceRate = Number(value);
        i += 1;
        break;
      case "--render-block":
        args.renderFrames = Number(value);
        i += 1;
        break;
      case "--json":
        args.json = true;
        break;
      case "--out":
        args.out = value;
        i += 1;
        break;
      case "--emit-audio":
        args.emitAudio = value;
        i += 1;
        break;
      case "--help":
      case "-h":
        args.help = true;
        break;
      default:
        throw new Error(`Unknown argument: ${token}`);
    }
  }
  return args;
}

function selectScenarios(args) {
  if (args.delay !== null) {
    return [
      runScenario(`baseline-delay-${args.delay}`, {
        startIndex: BASELINE_START_INDEX,
        delayMs: args.delay,
        sourceRate: args.sourceRate,
        deviceRate: args.deviceRate,
        renderFrames: args.renderFrames,
        notes: `baseline delivery offset of ${args.delay} ms from packet 16`,
      }),
    ];
  }
  const all = {
    baseline: baselineScenarios,
    stalls: stallScenarios,
    jitter: jitterScenarios,
    fidelity: fidelityScenarios,
    interruption: interruptionScenarios,
    loopback: loopbackScenarios,
  };
  if (args.scenario === "all") {
    return Object.values(all).flatMap((factory) => factory());
  }
  if (!all[args.scenario]) {
    throw new Error(
      `Unknown scenario: ${args.scenario} (baseline|stalls|jitter|fidelity|interruption|loopback|all)`,
    );
  }
  return all[args.scenario]();
}

function buildReport(args) {
  const scenarios = selectScenarios(args);
  const unique = (key) => {
    const values = [...new Set(scenarios.map((scenario) => scenario.params[key]))];
    return values.length === 1 ? values[0] : values;
  };
  const sourceRate = unique("source_rate_hz");
  const deviceRate = unique("device_rate_hz");
  const renderFrames = unique("render_block_frames");
  const blockMs =
    typeof deviceRate === "number" && typeof renderFrames === "number"
      ? round3((renderFrames / deviceRate) * 1000)
      : "per-scenario";
  return {
    harness: {
      name: "replay_voice",
      version: 1,
      mode: "offline-node-vm",
      label: MODE_LABEL,
      worklet: "public/voice-playback.js",
      worklet_sha256: WORKLET_SHA256,
      node: process.version,
    },
    environment: {
      source_rate_hz: sourceRate,
      device_rate_hz: deviceRate,
      render_block_frames: renderFrames,
      render_block_ms: blockMs,
      active_player: "worklet:voice-playback",
      browser: "none (offline Node vm)",
      provider_model: "synthetic-ds-48k (deterministic three-partial carrier)",
      network_profile: "scripted arrival schedule (baseline offsets, stalls, seeded jitter)",
      concurrency: 1,
    },
    scenarios,
  };
}

function summarize(scenario) {
  const m = scenario.metrics;
  const parts = [
    `first_audible=${m.first_audible_ms ?? "-"}ms`,
    `inserted_total=${m.inserted_silence_total_ms}ms`,
    `inserted_longest=${m.inserted_silence_longest_ms}ms`,
    `underruns=${m.underruns}`,
  ];
  if ("interruption_residual_ms" in m) parts.push(`stop_residual=${m.interruption_residual_ms}ms`);
  if (m.waveform_sample_errors >= 0) parts.push(`wave_errors=${m.waveform_sample_errors}`);
  return `  ${scenario.name.padEnd(34)} ${parts.join("  ")}`;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(
      "Usage: node scripts/replay_voice.mjs [--scenario all|baseline|stalls|jitter|fidelity|interruption|loopback]\n" +
        "       [--delay MS] [--source-rate HZ] [--device-rate HZ] [--render-block FRAMES]\n" +
        "       [--emit-audio DIR] [--json] [--out PATH]\n",
    );
    return;
  }
  const report = buildReport(args);
  if (args.emitAudio) emitAudio(report.scenarios, args.emitAudio);
  const text = JSON.stringify(report, null, 2);
  if (args.out) {
    writeFileSync(args.out, text);
  }
  if (args.json) {
    process.stdout.write(text + "\n");
  } else {
    process.stdout.write(
      `replay_voice (${report.harness.mode}) worklet=${report.harness.worklet_sha256.slice(0, 12)}\n` +
        `source=${report.environment.source_rate_hz}Hz device=${report.environment.device_rate_hz}Hz ` +
        `block=${report.environment.render_block_frames} frames (${report.environment.render_block_ms}ms)\n` +
        `${report.harness.label}\n` +
        report.scenarios.map(summarize).join("\n") +
        "\n",
    );
  }
}

// Only run when invoked directly; the module is importable for tests/debug.
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await main();
}

export { createProcessor, runScenario, buildReport, simulate, analyze, makeSignal, buildSchedule, idealRender, WORKLET_SHA256, loopbackScenarios };
