import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../scripts/browser_audio_loopback.mjs", import.meta.url));

test("no Chromium is a nonqualifying skip, never a pass", () => {
  const env = { ...process.env };
  delete env.CHROMIUM_BIN;
  const result = spawnSync(process.execPath, [script], { env, encoding: "utf8", timeout: 5_000 });
  assert.equal(result.status, 77, result.stderr);
  assert.equal(JSON.parse(result.stdout).status, "skip");
});

test("native generated-media loopback (explicit Chromium opt-in)", {
  skip: process.env.CHROMIUM_BIN ? false : "Set CHROMIUM_BIN to run the optional browser case",
}, (t) => {
  const noSandbox = process.env.ONEONE_BROWSER_LOOPBACK_ALLOW_NO_SANDBOX === "1";
  const result = spawnSync(process.execPath, [script, ...(noSandbox ? ["--no-sandbox"] : [])], {
    encoding: "utf8",
    timeout: 35_000,
  });
  if (result.status === 77) return t.skip(JSON.parse(result.stdout).reason);
  assert.equal(result.status, 0, result.stdout || result.stderr || String(result.error));
  const data = JSON.parse(result.stdout);
  assert.equal(data.status, "pass");
  assert.equal(data.audio.player, "worklet");
  assert.equal(data.audio.trackAfterStop, "ended");
  assert.equal(data.contextFailure.track, "ended");
  assert.equal(data.cancel.track, "ended");
});
