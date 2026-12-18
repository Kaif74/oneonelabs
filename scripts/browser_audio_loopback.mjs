#!/usr/bin/env node
/** Optional local Chromium qualification for the repo's actual Web Audio helpers. */
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { mkdtemp, readFile, rm, access } from "node:fs/promises";
import { constants } from "node:fs";
import { createRequire } from "node:module";
import { isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";
import { setTimeout as sleep } from "node:timers/promises";

const host = "127.0.0.1";
const mode = "synthetic-browser-loopback";
const RUN_DEADLINE_MS = 24_000;
const root = new URL("../", import.meta.url);
const args = new Set(process.argv.slice(2));
const require = createRequire(import.meta.url);
const help = `CHROMIUM_BIN=/absolute/path/to/chromium node scripts/browser_audio_loopback.mjs
Optional: --no-sandbox (only for a disposable, already-isolated container).
Uses the repo's installed TypeScript and Next WebSocket bundle. Never downloads tools.
Codes: 0 = synthetic browser pass; 1 = failed/inconclusive; 2 = usage; 77 = missing tools, not qualified.`;

function report(status, detail = {}) {
  console.log(JSON.stringify({ mode, status, ...detail }, null, 2));
  process.exitCode = status === "pass" ? 0 : status === "skip" ? 77 : 1;
}

function bounded(promise, ms, label, signal) {
  let timer, cancel;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} timed out`)), ms);
      if (signal) {
        cancel = () => reject(signal.reason);
        if (signal.aborted) cancel();
        else signal.addEventListener("abort", cancel, { once: true });
      }
    }),
  ]).finally(() => {
    clearTimeout(timer);
    if (cancel) signal.removeEventListener("abort", cancel);
  });
}

function runControl(deadlineMs = RUN_DEADLINE_MS) {
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(new Error("Whole browser fixture deadline exceeded")), deadlineMs,
  );
  const signals = new Map(["SIGINT", "SIGTERM"].map((name) => [
    name, () => controller.abort(new Error(`Browser fixture interrupted by ${name}`)),
  ]));
  for (const [name, handler] of signals) process.on(name, handler);
  return {
    signal: controller.signal,
    close() {
      clearTimeout(timer);
      for (const [name, handler] of signals) process.off(name, handler);
    },
  };
}

function localPort(server, signal) {
  return bounded(new Promise((resolve, reject) => {
    signal.throwIfAborted();
    server.once("error", reject);
    server.listen({ port: 0, host, signal }, () => resolve(server.address().port));
  }), 2_000, "Loopback listener", signal);
}

const rate = 16_000;
const replyPacketSamples = 320;
const replyPackets = 10;
const captureFrameBytes = 1_024;
const replyBytes = replyPacketSamples * replyPackets * 2;

function sendReply(socket) {
  socket.send(JSON.stringify({ type: "audio.started", sample_rate: rate, playback_id: "fixture" }));
  for (let packet = 0; packet < replyPackets; packet++) {
    const frame = Buffer.alloc(replyPacketSamples * 2);
    for (let index = 0; index < replyPacketSamples; index++) {
      const sample = Math.round(1_200 * Math.sin((packet * replyPacketSamples + index) * Math.PI / 20));
      frame.writeInt16LE(sample, index * 2);
    }
    socket.send(frame);
  }
  socket.send(JSON.stringify({ type: "audio.completed", playback_id: "fixture" }));
}

function makeFixtureServer(assets, WebSocketServer) {
  const sockets = new WebSocketServer({ noServer: true, maxPayload: captureFrameBytes });
  const state = { upgrades: 0, frames: [], close: null, socketError: false };
  const server = createServer((request, response) => {
    const authority = `${host}:${server.address().port}`;
    const source = request.method === "GET" && request.headers.host === authority
      ? assets.get(request.url) : undefined;
    if (!source) {
      response.writeHead(404, { "Cache-Control": "no-store" }).end();
      return;
    }
    const csp = `default-src 'none'; script-src 'self'; connect-src 'self' ws://${authority}; worker-src 'self'`;
    response.writeHead(200, {
      "Cache-Control": "no-store",
      "Content-Type": request.url === "/" ? "text/html; charset=utf-8" : "text/javascript; charset=utf-8",
      "Content-Security-Policy": csp,
      "Permissions-Policy": "microphone=(), camera=(), geolocation=()",
      "X-Content-Type-Options": "nosniff",
    }).end(source);
  });
  // The browser may use this server as its proxy. It never forwards requests.
  server.on("connect", (_request, socket) => socket.destroy());
  server.on("upgrade", (request, socket, head) => {
    const authority = `${host}:${server.address().port}`;
    if (request.url !== "/wire" || request.headers.host !== authority ||
        request.headers.origin !== `http://${authority}` || state.upgrades !== 0) {
      socket.destroy();
      return;
    }
    state.upgrades++;
    sockets.handleUpgrade(request, socket, head, (ws) => sockets.emit("connection", ws));
  });
  sockets.on("connection", (ws) => {
    ws.on("error", () => { state.socketError = true; });
    ws.on("close", (code) => { state.close = code; });
    ws.send(JSON.stringify({ type: "audio.ready", format: "pcm16", sample_rate: rate, channels: 1 }));
    ws.on("message", (frame, binary) => {
      if (!binary || frame.length !== captureFrameBytes || state.frames.length >= 8) {
        state.socketError = true;
        ws.close(1003);
        return;
      }
      state.frames.push(frame.length);
      if (state.frames.length === 3) sendReply(ws);
    });
  });
  return {
    state,
    server,
    close() {
      for (const ws of sockets.clients) ws.terminate();
      sockets.close();
      server.closeAllConnections();
      server.close();
    },
  };
}

function chromeLaunch(binary, profile, port, noSandbox, extraFlags = []) {
  // Keep loader, temp, locale and home settings; do not pass arbitrary app
  // or cloud credential environment variables to the browser.
  const envKeys = new Set([
    "PATH", "HOME", "USER", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "LANG", "LANGUAGE", "LC_ALL", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
    "FONTCONFIG_PATH", "XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
  ]);
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    envKeys.has(process.platform === "win32" ? key.toUpperCase() : key)
  ));
  return spawn(binary, [
    "--headless", "--no-first-run", "--mute-audio", "--disable-dev-shm-usage",
    "--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--disable-default-apps", "--disable-extensions",
    `--proxy-server=http://${host}:${port}`, "--proxy-bypass-list=127.0.0.1;localhost",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
    "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
    `--user-data-dir=${profile}`, ...(noSandbox ? ["--no-sandbox"] : []), ...extraFlags, "about:blank",
  ], {
    stdio: ["ignore", "ignore", "pipe"],
    env,
    detached: process.platform !== "win32",
  });
}

function signalBrowser(browser, signal) {
  if (!browser?.pid) return;
  try {
    if (process.platform === "win32") browser.kill(signal);
    else process.kill(-browser.pid, signal);
  } catch (error) {
    if (error.code !== "ESRCH") throw error;
  }
}

async function stopBrowser(browser, childExit) {
  if (!browser?.pid) return;
  try {
    signalBrowser(browser, "SIGTERM");
    await bounded(childExit, 1_000, "Chromium shutdown");
  } catch {
    signalBrowser(browser, "SIGKILL");
    await bounded(childExit, 1_000, "Chromium shutdown");
  } finally {
    // On POSIX, also remove leftovers in our own process group after the
    // main Chromium process exits. Windows has no negative-PID group signal.
    if (process.platform !== "win32") signalBrowser(browser, "SIGKILL");
  }
}

function devtoolsPort(browser, signal) {
  return bounded(new Promise((resolve, reject) => {
    let stderr = "";
    browser.stderr.on("data", (text) => {
      stderr = (stderr + text).slice(-4_096);
      const port = /DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)\//.exec(stderr)?.[1];
      if (port) resolve(port);
    });
    browser.once("error", reject);
    browser.once("exit", () => reject(new Error("Chromium exited before exposing its local DevTools endpoint")));
  }), 6_000, "Chromium launch", signal);
}

async function connectDevtools(browser, signal) {
  const port = await devtoolsPort(browser, signal);
  const pages = await (await fetch(`http://${host}:${port}/json/list`, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(3_000)]), redirect: "error",
  })).json();
  signal.throwIfAborted();
  const browserSocket = new URL(pages.find((page) => page.type === "page")?.webSocketDebuggerUrl ?? "invalid:");
  if (browserSocket.protocol !== "ws:" || browserSocket.hostname !== host || browserSocket.port !== port) {
    throw new Error("Refusing a non-loopback DevTools endpoint");
  }
  const ws = new WebSocket(browserSocket);
  const pending = new Map();
  let nextId = 0;
  try {
    await bounded(new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    }), 3_000, "DevTools connection", signal);
  } catch (error) {
    ws.close();
    throw error;
  }
  ws.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    const callback = pending.get(message.id);
    if (!callback) return;
    pending.delete(message.id);
    message.error ? callback.reject(new Error(message.error.message)) : callback.resolve(message.result);
  });
  return {
    async send(method, params = {}) {
      signal.throwIfAborted();
      const id = ++nextId;
      try {
        return await bounded(new Promise((resolve, reject) => {
          pending.set(id, { resolve, reject });
          ws.send(JSON.stringify({ id, method, params }));
        }), 3_000, method, signal);
      } finally {
        pending.delete(id);
      }
    },
    close: () => ws.close(),
  };
}

async function poll(read, signal, timeout = 8_000) {
  const end = performance.now() + timeout;
  while (performance.now() < end) {
    signal.throwIfAborted();
    let result;
    try {
      result = await read();
    } catch {
      // A navigation can briefly replace the document or DevTools context.
    }
    signal.throwIfAborted();
    if (result) return result;
    try { await sleep(50, null, { signal }); }
    catch (error) { signal.throwIfAborted(); throw error; }
  }
  throw new Error("The local browser fixture did not finish");
}

async function collect(devtools, port, signal, resultTimeoutMs = 14_000) {
  const evaluate = async (expression) => {
    const result = await devtools.send("Runtime.evaluate", { expression, returnByValue: true });
    return result.result.value;
  };
  const version = await devtools.send("Browser.getVersion");
  await devtools.send("Page.navigate", { url: `http://${host}:${port}/` });
  const button = await poll(
    () => evaluate("window.fixtureLoaded && document.querySelector('button').getBoundingClientRect().toJSON()"),
    signal,
  );
  const position = { x: button.x + button.width / 2, y: button.y + button.height / 2 };
  for (const type of ["mousePressed", "mouseReleased"]) {
    await devtools.send("Input.dispatchMouseEvent", { type, ...position, button: "left", clickCount: 1 });
  }
  return { browser: version.product, ...(await poll(() => evaluate("window.fixtureResult"), signal, resultTimeoutMs)) };
}

function verdict(result, network) {
  const audio = result.audio;
  return Boolean(
    audio && !result.error && !network.socketError && network.close === 1000 && network.upgrades === 1 &&
    network.frames.length >= 3 && audio.syntheticMediaRequests === 1 && audio.nonzeroCapture &&
    audio.events.join(",") === "audio.ready,audio.started,audio.completed" &&
    audio.pcm16Mono16k && audio.replyBytes === replyBytes && audio.player === "worklet" &&
    audio.resampling === (audio.deviceRate === rate ? "device-rate" : "band-limited") &&
    audio.drainedSamples >= replyPacketSamples * replyPackets &&
    audio.firstPcmReceivedMs != null && audio.firstGraphProgressMs != null &&
    audio.firstGraphProgressMs >= audio.firstPcmReceivedMs && audio.trackAfterStop === "ended" &&
    result.contextFailure?.error === "NotSupportedError" && result.contextFailure.track === "ended" &&
    result.cancel?.rejectedBeforeMedia && result.cancel.error === "AbortError" && result.cancel.track === "ended"
  );
}

async function run(binary, ts, WebSocketServer) {
  const control = runControl();
  const { signal } = control;
  let profile, fixture, browser, devtools, childExit, evidence;
  try {
    const source = await readFile(new URL("src/lib/audio-client.ts", root), { encoding: "utf8", signal });
    const assets = new Map([
      ["/", "<!doctype html><html lang=en><title>OneOne browser audio fixture</title><button>Run generated audio loopback</button><script type=module src=/fixture.js></script></html>"],
      ["/audio-client.js", ts.transpileModule(source, {
        compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
      }).outputText],
      ["/fixture.js", await readFile(new URL("./browser_audio_loopback_fixture.mjs", import.meta.url), { signal })],
    ]);
    for (const file of ["voice-capture.js", "voice-playback.js", "voice-resampler.js"]) {
      assets.set(`/${file}`, await readFile(new URL(`public/${file}`, root), { signal }));
    }

    profile = await mkdtemp(join(tmpdir(), "oneone-chromium-audio-"));
    signal.throwIfAborted();
    fixture = makeFixtureServer(assets, WebSocketServer);
    const port = await localPort(fixture.server, signal);
    signal.throwIfAborted();
    browser = chromeLaunch(binary, profile, port, args.has("--no-sandbox"));
    childExit = new Promise((resolve) => {
      browser.once("exit", resolve);
      browser.once("error", resolve);
    });
    devtools = await connectDevtools(browser, signal);
    const result = await collect(devtools, port, signal);
    if (fixture.state.upgrades) await poll(() => fixture.state.close !== null, signal, 1_000);
    evidence = { ...result, websocket: fixture.state };
  } catch (error) {
    signal.throwIfAborted();
    throw error;
  } finally {
    try {
      devtools?.close();
      await stopBrowser(browser, childExit);
    } finally {
      try {
        fixture?.close();
        if (profile) await rm(profile, { recursive: true, force: true });
      } finally {
        control.close();
      }
    }
  }
  signal.throwIfAborted();
  report(verdict(evidence, fixture.state) ? "pass" : "fail", evidence);
}

async function main() {
  if (args.has("--help")) { console.log(help); return; }
  if ([...args].some((arg) => arg !== "--no-sandbox")) {
    console.error(help);
    process.exitCode = 2;
    return;
  }
  const binary = process.env.CHROMIUM_BIN;
  try {
    if (!binary || !isAbsolute(binary)) throw new Error("Set CHROMIUM_BIN to an absolute existing Chromium path.");
    await access(binary, constants.X_OK);
  } catch {
    report("skip", { reason: "Chromium unavailable. Set CHROMIUM_BIN to an absolute existing executable; no browser was qualified." });
    return;
  }
  let ts, WebSocketServer;
  try {
    ts = require("typescript");
    ({ WebSocketServer } = require("next/dist/compiled/ws"));
    if (!WebSocketServer || typeof WebSocket !== "function") throw new Error("Missing local support");
  } catch {
    report("skip", { reason: "Node WebSocket or the repo's existing local TypeScript/Next WebSocket bundle is unavailable; no browser was qualified." });
    return;
  }
  await run(binary, ts, WebSocketServer);
}

export { chromeLaunch, collect, connectDevtools, localPort, runControl, stopBrowser };

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    await main();
  } catch (error) {
    report("fail", { reason: error instanceof Error ? error.message : "Local browser fixture failed" });
  }
}
