import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../public/voice-playback.js", import.meta.url), "utf8");

test("a completed short reply drains while the next reply is still buffering", () => {
  const progress = [];
  let VoicePlayback;
  runInNewContext(source, {
    sampleRate: 48000,
    AudioWorkletProcessor: class {
      port = { postMessage: (event) => progress.push(event) };
    },
    registerProcessor: (_name, processor) => { VoicePlayback = processor; },
  });
  const player = new VoicePlayback();
  const send = (data) => player.port.onmessage({ data });
  const packet = (revision, value) => send({
    type: "pcm", chunk: new Int16Array(960).fill(value).buffer, rate: 48000, revision,
  });
  function render() {
    const output = new Float32Array(2048);
    player.process([], [[output]]);
    return output;
  }

  packet(1, 1024);
  send({ type: "finish" });
  packet(2, 2048);
  const first = render();
  assert.ok(first.slice(0, 960).every((sample) => sample === 1024 / 32768));
  assert.ok(first.slice(960).every((sample) => sample === 0));
  assert.deepEqual(progress.filter((event) => event.complete).map((event) => event.revision), [1]);

  send({ type: "finish" });
  const second = render();
  assert.ok(second.slice(0, 960).every((sample) => sample === 2048 / 32768));
  assert.deepEqual(progress.filter((event) => event.complete).map((event) => event.revision), [1, 2]);
});
