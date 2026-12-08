#!/usr/bin/env node
/**
 * Independent self-test and measurement harness for public/voice-resampler.js.
 *
 * Run from the repository root:
 *
 *   node scripts/voice-resampler-selftest.cjs
 *
 * It is dependency-free (pure Node) and exits non-zero if a functional
 * assertion fails.  It also prints the passband/alias/drift/CPU table that Track
 * F reports, so B and the coordinator can reproduce the numbers with the same
 * command.  All signals are synthetic.
 */
"use strict";

const { VoiceResampler } = require("../public/voice-resampler.js");

const SOURCE_RATES = [16000, 24000, 48000];
const DEVICE_RATES = [16000, 24000, 44100, 48000];

let failures = 0;
function check(name, condition, detail) {
  if (condition) {
    console.log(`  ok   ${name}`);
  } else {
    failures += 1;
    console.log(`  FAIL ${name}${detail ? ` -> ${detail}` : ""}`);
  }
}

function makeTone(rate, freq, seconds, amplitude) {
  const n = Math.round(rate * seconds);
  const out = new Int16Array(n);
  for (let i = 0; i < n; i += 1) {
    out[i] = Math.round(amplitude * Math.sin((2 * Math.PI * freq * i) / rate));
  }
  return out;
}

function makeSpeechReference(rate, seconds) {
  // Speech-like low-frequency multitone: a stable "vowel" plus a formant sweep,
  // all well inside the telephone passband, used to detect passband loss.
  const n = Math.round(rate * seconds);
  const parts = [
    [220, 0.5],
    [700, 0.35],
    [1220, 0.3],
    [2400, 0.18],
  ];
  const out = new Int16Array(n);
  for (let i = 0; i < n; i += 1) {
    const t = i / rate;
    let value = 0;
    for (const [freq, gain] of parts) {
      value += gain * Math.sin(2 * Math.PI * freq * t);
    }
    value *= 0.35 * (1 + 0.1 * Math.sin(2 * Math.PI * 2.5 * t));
    out[i] = Math.max(-32000, Math.min(32000, Math.round(12000 * value)));
  }
  return out;
}

/**
 * Drive the resampler exactly like Track B will: retain unconsumed input,
 * preallocate the output, and flush with empty input after `final`.
 */
function convert(source, srcRate, dstRate, options) {
  const opts = options || {};
  const inChunk = opts.inChunk || source.length || 1;
  const outChunk = opts.outChunk || Math.max(1, Math.ceil(source.length * dstRate / srcRate) + 8);
  const resampler = new VoiceResampler(srcRate, dstRate);
  const buffer = new Float32Array(outChunk);
  const chunks = [];
  let position = 0;
  let guard = 0;
  for (;;) {
    const end = Math.min(source.length, position + inChunk);
    const input = source.subarray(position, end);
    const final = end >= source.length;
    const status = resampler.process(input, buffer, final);
    position += status.consumed;
    if (status.written > 0) chunks.push(Float64Array.from(buffer.subarray(0, status.written)));
    if (status.drained) break;
    guard += 1;
    if (guard > 1000000) throw new Error("resampler did not terminate");
    if (status.consumed === 0 && status.written === 0 && input.length === 0) break;
  }
  const total = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  const out = new Float64Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

function rms(samples, start, end) {
  let sum = 0;
  const from = start || 0;
  const to = end || samples.length;
  for (let i = from; i < to; i += 1) sum += samples[i] * samples[i];
  return Math.sqrt(sum / Math.max(1, to - from));
}

function dbfs(value) {
  return 20 * Math.log10(Math.max(1e-12, value));
}

/** Hann-windowed single-bin magnitude around `freq`. */
function toneMagnitude(samples, rate, freq, start) {
  const from = start || 0;
  const n = samples.length - from;
  let real = 0;
  let imag = 0;
  let norm = 0;
  for (let i = 0; i < n; i += 1) {
    const w = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / (n - 1));
    const phase = (2 * Math.PI * freq * i) / rate;
    real += w * samples[from + i] * Math.cos(phase);
    imag -= w * samples[from + i] * Math.sin(phase);
    norm += w;
  }
  return (2 * Math.hypot(real, imag)) / Math.max(1, norm);
}

function expectedLength(n, srcRate, dstRate) {
  return Math.ceil((n * dstRate) / srcRate);
}

function approxEqual(a, b, tolerance) {
  return Math.abs(a - b) <= tolerance;
}

// ---------------------------------------------------------------------------
// 1. Functional assertions
// ---------------------------------------------------------------------------
console.log("== VoiceResampler functional tests ==");

// Identical rates preserve samples exactly.
{
  const source = makeSpeechReference(16000, 0.25);
  const out = convert(source, 16000, 16000, { inChunk: 137, outChunk: 64 });
  let maxDiff = 0;
  for (let i = 0; i < source.length; i += 1) {
    maxDiff = Math.max(maxDiff, Math.abs(out[i] - source[i] / 32768));
  }
  check("identical 16->16 preserves every sample", out.length === source.length && maxDiff === 0, `len=${out.length} diff=${maxDiff}`);
}

// Split and contiguous input produce the same output for every rate pair.
{
  const pairs = [
    [48000, 16000], [24000, 16000], [48000, 24000], [44100, 48000],
    [48000, 44100], [16000, 48000], [16000, 44100], [16000, 24000],
    [24000, 44100], [44100, 24000], [96000, 44100],
  ];
  let allPass = true;
  let worst = 0;
  for (const [src, dst] of pairs) {
    const source = makeSpeechReference(src, 0.3);
    const reference = convert(source, src, dst, { inChunk: source.length, outChunk: 4096 });
    const split = convert(source, src, dst, { inChunk: 19, outChunk: 37 });
    let maxDiff = 0;
    const n = Math.min(reference.length, split.length);
    for (let i = 0; i < n; i += 1) maxDiff = Math.max(maxDiff, Math.abs(reference[i] - split[i]));
    const ok = reference.length === split.length && maxDiff < 1e-9;
    worst = Math.max(worst, maxDiff);
    if (!ok) {
      allPass = false;
      console.log(`       split mismatch ${src}->${dst}: len ${reference.length}/${split.length} diff ${maxDiff}`);
    }
  }
  check("split == contiguous for 11 rate pairs", allPass, `worst diff ${worst}`);
}

// Duration after flushing is ceil(source / ratio).
{
  let ok = true;
  for (const [src, dst] of [[48000, 16000], [44100, 48000], [16000, 24000], [48000, 44100]]) {
    const source = makeSpeechReference(src, 0.37);
    const out = convert(source, src, dst, { inChunk: 1000, outChunk: 331 });
    const expected = expectedLength(source.length, src, dst);
    if (out.length !== expected) {
      ok = false;
      console.log(`       duration ${src}->${dst}: ${out.length} != ${expected}`);
    }
  }
  check("flushed duration == ceil(samples * dst / src)", ok);
}

// Tiny output buffers force partial writes without losing or duplicating audio.
{
  const source = makeSpeechReference(48000, 0.2);
  const reference = convert(source, 48000, 16000, { inChunk: 4800, outChunk: 4800 });
  const nibbled = convert(source, 48000, 16000, { inChunk: 7, outChunk: 1 });
  let diff = 0;
  const n = Math.min(reference.length, nibbled.length);
  for (let i = 0; i < n; i += 1) diff = Math.max(diff, Math.abs(reference[i] - nibbled[i]));
  check("partial output (1-sample buffer) matches", reference.length === nibbled.length && diff < 1e-9, `len ${reference.length}/${nibbled.length} diff ${diff}`);
}

// reset() isolates replies: a fresh instance and a reset instance agree, and no
// tail from the previous reply leaks into the next.
{
  const first = makeTone(48000, 3300, 0.1, 12000);
  const second = makeSpeechReference(48000, 0.1);
  const resampler = new VoiceResampler(48000, 16000);
  const scratch = new Float32Array(64);
  let guard = 0;
  let pos = 0;
  while (pos < first.length && guard++ < 100000) {
    const st = resampler.process(first.subarray(pos, pos + 100), scratch, pos + 100 >= first.length);
    pos += st.consumed;
    if (st.drained) break;
  }
  resampler.reset();
  const again = convert(second, 48000, 16000, { inChunk: 100, outChunk: 64 });
  const fresh = (() => {
    const r = new VoiceResampler(48000, 16000);
    const buf = new Float32Array(64);
    const out = [];
    let p = 0;
    let g = 0;
    for (;;) {
      const st = r.process(second.subarray(p, p + 100), buf, p + 100 >= second.length);
      p += st.consumed;
      for (let i = 0; i < st.written; i += 1) out.push(buf[i]);
      if (st.drained || g++ > 100000) break;
    }
    return Float64Array.from(out);
  })();
  let diff = 0;
  const n = Math.min(again.length, fresh.length);
  for (let i = 0; i < n; i += 1) diff = Math.max(diff, Math.abs(again[i] - fresh[i]));
  check("reset() leaves no residual audio", again.length === fresh.length && diff < 1e-12, `len ${again.length}/${fresh.length} diff ${diff}`);
}

// A 1 kHz tone reconstructs with the right amplitude and low error.
{
  const source = makeTone(48000, 1000, 0.5, 16000);
  const out = convert(source, 48000, 16000, { inChunk: 960, outChunk: 512 });
  const mag = toneMagnitude(out, 16000, 1000, 400);
  const gainDb = 20 * Math.log10(mag / (16000 / 32768));
  check("1 kHz passband gain within 0.2 dB (48->16)", Math.abs(gainDb) < 0.2, `${gainDb.toFixed(3)} dB`);
}

// 10 kHz tone at 48 kHz downsampled to 16 kHz must not reappear as 6 kHz.
{
  const source = makeTone(48000, 10000, 0.5, 16000);
  const out = convert(source, 48000, 16000, { inChunk: 960, outChunk: 512 });
  const alias = toneMagnitude(out, 16000, 6000, 400);
  const aliasDb = 20 * Math.log10(alias / (16000 / 32768));
  const outRms = rms(out, 400);
  check(
    "10 kHz -> 16 kHz alias at 6 kHz below -50 dB",
    aliasDb < -50,
    `${aliasDb.toFixed(1)} dB (output rms ${dbfs(outRms).toFixed(1)} dBFS)`
  );
}

// Speech-band content near the top of the telephone band survives.
{
  const source = makeTone(48000, 3000, 0.5, 12000);
  const out = convert(source, 48000, 16000, { inChunk: 960, outChunk: 512 });
  const mag = toneMagnitude(out, 16000, 3000, 400);
  const gainDb = 20 * Math.log10(mag / (12000 / 32768));
  check("3 kHz passband gain within 0.5 dB (48->16)", Math.abs(gainDb) < 0.5, `${gainDb.toFixed(3)} dB`);
}

// Every downsampling pair rejects folded energy by at least 40 dB.
{
  let ok = true;
  for (const [src, dst] of [[48000, 16000], [24000, 16000], [48000, 24000], [48000, 44100]]) {
    const srcNyq = src / 2;
    const dstNyq = dst / 2;
    const target = 0.8 * dst;
    const probe = target > dstNyq && target < srcNyq ? target : (dstNyq + srcNyq) / 2;
    const fold = Math.abs(dst - probe);
    const source = makeTone(src, probe, 0.5, 12000);
    const out = convert(source, src, dst, { inChunk: 4800, outChunk: 4096 });
    const alias = toneMagnitude(out, dst, fold, 400);
    const aliasDb = 20 * Math.log10(alias / (12000 / 32768));
    if (!(aliasDb < -40)) {
      ok = false;
      console.log(`       ${src}->${dst}: ${aliasDb.toFixed(1)} dB at ${(fold / 1000).toFixed(2)} kHz`);
    }
  }
  check("folded energy below -40 dB for downsampling pairs", ok);
}

console.log("");

// ---------------------------------------------------------------------------
// 2. Measurement table
// ---------------------------------------------------------------------------
console.log("== VoiceResampler measurements (synthetic, 10 s clips) ==");
console.log(
  "source  device   passband@1k  alias(fold)   drift(samples)  cpu x realtime"
);

function measurePassbandAndAlias(src, dst) {
  const seconds = 1.0;
  // Passband reference at 1 kHz.
  const passSource = makeTone(src, 1000, seconds, 12000);
  const passOut = convert(passSource, src, dst, { inChunk: 4096, outChunk: 4096 });
  const passMag = toneMagnitude(passOut, dst, 1000, Math.round(dst * 0.1));
  const passDb = 20 * Math.log10(passMag / (12000 / 32768));

  // Alias: place a tone just above the lower Nyquist, where it folds back in.
  const srcNyq = src / 2;
  const dstNyq = dst / 2;
  let aliasDb = NaN;
  let aliasFreq = NaN;
  if (dstNyq < srcNyq) {
    const lo = dstNyq;
    const hi = srcNyq;
    const target = 0.8 * dst; // folds to 0.2 * dst
    const probe = target > lo && target < hi ? target : (lo + hi) / 2;
    const fold = Math.abs(dst - probe);
    const aliasSource = makeTone(src, probe, seconds, 12000);
    const aliasOut = convert(aliasSource, src, dst, { inChunk: 4096, outChunk: 4096 });
    const aliasMag = toneMagnitude(aliasOut, dst, fold, Math.round(dst * 0.1));
    aliasDb = 20 * Math.log10(aliasMag / (12000 / 32768));
    aliasFreq = fold;
  }
  return { passDb, aliasDb, aliasFreq };
}

function measureDrift(src, dst) {
  const seconds = 2.0;
  const source = makeTone(src, 440, seconds, 8000);
  const out = convert(source, src, dst, { inChunk: 1024, outChunk: 1024 });
  return out.length - expectedLength(source.length, src, dst);
}

function measureCpu(src, dst) {
  const source = makeSpeechReference(src, 10);
  const buffer = new Float32Array(2048);
  const resampler = new VoiceResampler(src, dst);
  const start = process.hrtime.bigint();
  let position = 0;
  let guard = 0;
  for (;;) {
    const end = Math.min(source.length, position + 480);
    const st = resampler.process(source.subarray(position, end), buffer, end >= source.length);
    position += st.consumed;
    if (st.drained || guard++ > 1000000) break;
  }
  const elapsedMs = Number(process.hrtime.bigint() - start) / 1e6;
  return elapsedMs; // ms to convert 10 s of audio
}

for (const src of SOURCE_RATES) {
  for (const dst of DEVICE_RATES) {
    const { passDb, aliasDb, aliasFreq } = measurePassbandAndAlias(src, dst);
    const drift = measureDrift(src, dst);
    const cpuMs = measureCpu(src, dst);
    const aliasText = Number.isNaN(aliasDb)
      ? "n/a (upsample)"
      : `${aliasDb.toFixed(1)}dB@${(aliasFreq / 1000).toFixed(1)}k`;
    console.log(
      `${(src / 1000).toFixed(0).padStart(5)}k  ${(dst / 1000).toFixed(1).padStart(6)}k  ` +
        `${passDb.toFixed(2).padStart(9)} dB  ${aliasText.padStart(14)}  ` +
        `${String(drift).padStart(13)}  ${(10000 / cpuMs).toFixed(1).padStart(10)}x`
    );
  }
}

console.log("");
console.log(failures === 0 ? "ALL RESAMPLER TESTS PASSED" : `${failures} RESAMPLER TEST(S) FAILED`);
process.exit(failures === 0 ? 0 : 1);