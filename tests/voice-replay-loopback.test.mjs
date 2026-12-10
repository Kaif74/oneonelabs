// Loopback acceptance: a gap injected after healthy model+TTS timings must
// surface as a delivery failure / playback underrun, not silent data loss.
// Run with: node --test tests/voice-replay-loopback.test.mjs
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
