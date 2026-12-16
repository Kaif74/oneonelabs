import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm, stat, writeFile } from "node:fs/promises";
import { basename, join } from "node:path";
import { tmpdir } from "node:os";
import { setTimeout as sleep } from "node:timers/promises";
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

test("interruption reaps a stubborn local browser process and removes its profile", {
  skip: process.platform === "win32" ? "This signal/process-group fixture is POSIX only" : false,
  timeout: 12_000,
}, async () => {
  const dir = await mkdtemp(join(tmpdir(), "oneone-browser-signal-test-"));
  const fake = join(dir, "fake-chromium");
  const marker = join(dir, "started.json");
  let runner, exited;
  let context, stdout = "", stderr = "";
  try {
    await writeFile(fake, `#!/usr/bin/env node
const fs = require('node:fs');
const p = require('node:path');
const profile = process.argv.find(arg => arg.startsWith('--user-data-dir=')).split('=')[1];
process.on('SIGTERM', () => {});
fs.writeFileSync(p.join(__dirname, 'started.json'), JSON.stringify({ profile, pid: process.pid }));
setInterval(() => {}, 500);
`, { mode: 0o700 });
    runner = spawn(process.execPath, [script], {
      env: { ...process.env, CHROMIUM_BIN: fake },
      stdio: ["ignore", "pipe", "pipe"],
    });
    exited = once(runner, "close");
    runner.stdout.on("data", (chunk) => { stdout += chunk; });
    runner.stderr.on("data", (chunk) => { stderr += chunk; });
    for (let attempt = 0; attempt < 100 && !context; attempt++) {
      try { context = JSON.parse(await readFile(marker, "utf8")); }
      catch (error) { if (error.code !== "ENOENT") throw error; }
      if (!context) await sleep(30);
    }
    assert.ok(context, stderr || stdout || "local fake Chromium did not start");
    assert.match(basename(context.profile), /^oneone-chromium-audio-/);
    runner.kill("SIGTERM");
    const [status, signal] = await exited;
    assert.equal(status, 1, stderr || stdout);
    assert.equal(signal, null, "runner must handle the signal, not die mid-cleanup");
    assert.match(JSON.parse(stdout).reason, /interrupted by SIGTERM/);
    assert.throws(() => process.kill(context.pid, 0), { code: "ESRCH" });
    await assert.rejects(stat(context.profile), { code: "ENOENT" });
  } finally {
    if (runner && runner.exitCode === null && runner.signalCode === null) {
      runner.kill("SIGTERM");
      await exited;
    }
    await rm(dir, { recursive: true, force: true });
  }
});
