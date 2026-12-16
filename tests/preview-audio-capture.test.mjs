import assert from "node:assert/strict";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import { startMicrophone } from "../src/lib/audio-client.ts";

class FakeContext {
  constructor() {
    this.sampleRate = 16000;
    this.state = "running";
    this.destination = {};
    this.closeCount = 0;
    this.source = graphNode();
    this.processor = graphNode();
    this.mute = { ...graphNode(), gain: { value: 1 } };
    contexts.push(this);
  }
  async resume() {}
  async close() { this.closeCount++; }
  createMediaStreamSource() { return this.source; }
  createScriptProcessor() { return this.processor; }
  createGain() { return this.mute; }
}

function graphNode() {
  return { disconnected: 0, connect() {}, disconnect() { this.disconnected++; } };
}

function media() {
  const track = { stops: 0, readyState: "live", stop() { this.stops++; this.readyState = "ended"; } };
  return { track, stream: { getTracks: () => [track] } };
}

function fakePermission(getUserMedia) {
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia } });
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

let contexts = [];
test.beforeEach(() => {
  contexts = [];
  globalThis.AudioContext = FakeContext;
});

test("permission denial does not allocate a capture audio context", async () => {
  fakePermission(async () => { throw new DOMException("not allowed", "NotAllowedError"); });
  await assert.rejects(startMicrophone(() => {}), { name: "NotAllowedError" });
  assert.deepEqual(contexts, []);
});

test("both failed context constructors immediately stop an already granted track", async () => {
  const { track, stream } = media();
  fakePermission(async () => stream);
  globalThis.AudioContext = class {
    constructor() { throw new Error("no capture context"); }
  };
  await assert.rejects(startMicrophone(() => {}), /no capture context/);
  assert.equal(track.readyState, "ended");
  assert.equal(track.stops, 1);
});

test("fallback graph failure disposes the partial source, context and mic", async () => {
  const { track, stream } = media();
  fakePermission(async () => stream);
  globalThis.AudioContext = class extends FakeContext {
    createScriptProcessor() { throw new Error("script processor unavailable"); }
  };
  await assert.rejects(startMicrophone(() => {}), /script processor unavailable/);
  assert.equal(track.stops, 1);
  assert.equal(contexts[0].source.disconnected, 1);
  assert.equal(contexts[0].closeCount, 1);
});

test("a browser that keeps capture suspended stops the granted track", async () => {
  const { track, stream } = media();
  fakePermission(async () => stream);
  globalThis.AudioContext = class extends FakeContext {
    constructor() { super(); this.state = "suspended"; }
  };
  await assert.rejects(startMicrophone(() => {}), /did not enable microphone audio/);
  assert.equal(track.stops, 1);
  assert.equal(contexts[0].closeCount, 1);
  assert.equal(contexts[0].processor.onaudioprocess, undefined);
});

test("an ignored permission prompt is cancellable; a late stream is only disposed", async () => {
  const { track, stream } = media();
  const permission = deferred();
  const controller = new AbortController();
  fakePermission(() => permission.promise);
  const opening = startMicrophone(() => assert.fail("canceled capture sent audio"), 16000, controller.signal);
  controller.abort();
  await assert.rejects(opening, { name: "AbortError" });
  assert.deepEqual(contexts, []);
  permission.resolve(stream);
  await setImmediate();
  assert.equal(track.stops, 1);
  assert.deepEqual(contexts, []);
});

test("aborting while loading capture worklet closes graph; late module cannot open it", async () => {
  const { track, stream } = media();
  const moduleReady = deferred();
  const controller = new AbortController();
  fakePermission(async () => stream);
  globalThis.AudioContext = class extends FakeContext {
    constructor() { super(); this.audioWorklet = { addModule: () => moduleReady.promise }; }
  };
  globalThis.AudioWorkletNode = class {
    constructor() { assert.fail("aborted attempt installed an AudioWorklet"); }
  };
  const opening = startMicrophone(() => assert.fail("canceled capture sent audio"), 16000, controller.signal);
  await setImmediate();
  controller.abort();
  await assert.rejects(opening, { name: "AbortError" });
  moduleReady.resolve();
  await setImmediate();
  assert.equal(track.stops, 1);
  assert.equal(contexts[0].closeCount, 1);
});

test("successful capture closes once even after abort and a repeated stop", async () => {
  const { track, stream } = media();
  const controller = new AbortController();
  fakePermission(async () => stream);
  const mic = await startMicrophone(() => {}, 16000, controller.signal);
  controller.abort();
  mic.stop();
  assert.equal(track.stops, 1);
  assert.equal(contexts[0].closeCount, 1);
  assert.equal(contexts[0].processor.onaudioprocess, null);
});

