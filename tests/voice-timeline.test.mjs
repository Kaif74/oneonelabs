// Bounded-fields test for the browser voice timeline. Run with:
//   node --test tests/voice-timeline.test.mjs
//
// recordPlaybackSummary must copy only enumerated, bounded fields so no browser
// content can reach the timeline even when the caller passes a hostile object.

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
