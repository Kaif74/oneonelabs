// Optional synthetic wire-to-worklet replay run by the authenticated regression.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createProcessor } from "./replay_voice.mjs";

const trace = JSON.parse(readFileSync(0, "utf8"));
const deviceRate = 48000;
const { processor, messages } = createProcessor(deviceRate);
const receive = (data) => processor.port.onmessage({ data });
const render = () => {
  const output = new Float32Array(128);
  processor.process([], [[output]]);
  assert.ok(output.every(Number.isFinite));
  return output;
};

const replies = [];
const markers = [2000, 4000, -6000];
let active = null;
let cutId = null;
let closed = false;
let revision = 0;

for (const event of trace) {
  assert.ok(!closed, "no event after End");
  switch (event.type) {
    case "audio.started":
      assert.equal(active, null);
      assert.equal(event.sample_rate, deviceRate);
      active = { id: event.playback_id, index: replies.length, samples: 0 };
      replies.push(active.id);
      receive({ type: "begin", playbackId: active.id, sourceRate: deviceRate });
      break;
    case "pcm": {
      assert.ok(active, "no wire PCM while stopped or drained");
      const bytes = Uint8Array.from(Buffer.from(event.pcm, "base64"));
      assert.ok(bytes.length > 0 && bytes.length % 2 === 0);
      active.samples += bytes.length / 2;
      receive({ type: "pcm", chunk: bytes.buffer, rate: deviceRate, revision: ++revision });
      break;
    }
    case "audio.interrupted": {
      assert.equal(active.id, event.playback_id);
      assert.equal(active.index, 1, "interrupt the first caller reply, not the greeting");
      assert.ok(active.samples > 128, "interrupted reply has unsounded queued audio");
      assert.ok(render().every((value) => value === markers[1] / 32768));
      receive({ type: "stop" });
      const stop = messages.find((message) => message.playbackId === active.id && message.state === "stopped");
      assert.equal(stop?.playedSamples, 128);
      assert.ok(render().every((value) => value === 0), "stop clears the previous reply");
      cutId = active.id;
      active = null;
      break;
    }
    case "audio.completed": {
      // Aura's clear acknowledgment can complete a reply that was already
      // stopped. It must not cause audio to play again.
      if (event.playback_id === cutId) {
        assert.equal(active, null);
        assert.ok(render().every((value) => value === 0));
        break;
      }
      assert.equal(active.id, event.playback_id);
      receive({ type: "finish" });
      let rendered = 0;
      for (let block = 0; block < Math.ceil(active.samples / 128) + 2; block++) {
        for (const sample of render()) {
          if (sample === 0) continue;
          assert.equal(sample, markers[active.index] / 32768, "no samples from another reply");
          rendered++;
        }
      }
      assert.equal(rendered, active.samples);
      const drain = messages.find((message) => message.playbackId === active.id && message.state === "drained");
      assert.equal(drain?.playedSamples, active.samples);
      active = null;
      break;
    }
    case "close":
      assert.equal(active, null, "replacement reply drained before End");
      assert.equal(event.code, 1000);
      receive({ type: "stop" });
      assert.ok(render().every((value) => value === 0));
      closed = true;
      break;
    default:
      assert.fail("Unexpected synthetic trace event: " + event.type);
  }
}

assert.equal(new Set(replies).size, 3, "greeting and two reply playback identities");
assert.ok(cutId && closed);
console.log("offline-worklet-pass");
