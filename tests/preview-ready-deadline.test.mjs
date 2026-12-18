import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../src/lib/preview-ready-deadline.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
});
const exports = {};
new Function("exports", outputText)(exports);
const { PREVIEW_SETUP_MS, armPreviewReadyDeadline } = exports;

function createClock() {
  const pending = new Map();
  let now = 0;
  let next = 0;
  return {
    clearTimeout: (id) => pending.delete(id),
    setTimeout(callback, delay) {
      const id = ++next;
      pending.set(id, { callback, due: now + delay });
      return id;
    },
    advance(ms) {
      now += ms;
      for (const [id, task] of pending) {
        if (task.due <= now) {
          pending.delete(id);
          task.callback();
        }
      }
    },
  };
}

test("voice setup stays bounded while a connection ticket is pending", () => {
  const clock = createClock();
  const timeouts = [];
  const attempt = {
    audio: true,
    startupTimer: clock.setTimeout(() => timeouts.push("setup"), PREVIEW_SETUP_MS),
  };
  armPreviewReadyDeadline(attempt, "ticket", clock, () => timeouts.push("voice"));
  assert.equal(attempt.readyTimer, undefined);
  clock.advance(19_999);
  assert.deepEqual(timeouts, []);
  clock.advance(1);
  assert.deepEqual(timeouts, ["setup"]);
});

test("a voice socket gets the full provider-ready window after ticket and prep", () => {
  const clock = createClock();
  const timeouts = [];
  const attempt = {
    audio: true,
    startupTimer: clock.setTimeout(() => timeouts.push("setup"), PREVIEW_SETUP_MS),
  };
  armPreviewReadyDeadline(attempt, "ticket", clock, () => timeouts.push("voice"));
  clock.advance(19_000);
  armPreviewReadyDeadline(attempt, "socket", clock, () => timeouts.push("voice"));
  // Both the legacy 20 s setup cap and the runtime's 10 s speech open limit
  // elapse without prematurely timing out the browser's new socket.
  clock.advance(14_999);
  assert.deepEqual(timeouts, []);
  clock.advance(1);
  assert.deepEqual(timeouts, ["voice"]);
});

test("text preview keeps its original 8 s deadline starting at ticket creation", () => {
  const clock = createClock();
  const timeouts = [];
  const attempt = {
    audio: false,
    startupTimer: clock.setTimeout(() => timeouts.push("setup"), PREVIEW_SETUP_MS),
  };
  armPreviewReadyDeadline(attempt, "ticket", clock, () => timeouts.push("text"));
  clock.advance(3_500);
  armPreviewReadyDeadline(attempt, "socket", clock, () => timeouts.push("wrong phase"));
  clock.advance(4_499);
  assert.deepEqual(timeouts, []);
  clock.advance(1);
  assert.deepEqual(timeouts, ["text"]);
  assert.notEqual(attempt.startupTimer, undefined);
});

test("clearing the post-ticket deadline handles readiness or cancellation without a late timeout", () => {
  const clock = createClock();
  const timeouts = [];
  const attempt = {
    audio: true,
    startupTimer: clock.setTimeout(() => timeouts.push("setup"), PREVIEW_SETUP_MS),
  };
  armPreviewReadyDeadline(attempt, "socket", clock, () => timeouts.push("voice"));
  const current = attempt.readyTimer;
  clock.advance(9_000);
  armPreviewReadyDeadline(attempt, "socket", clock, () => timeouts.push("repeat"));
  assert.equal(attempt.readyTimer, current);
  clock.clearTimeout(attempt.readyTimer);
  clock.advance(30_000);
  assert.deepEqual(timeouts, []);
});
