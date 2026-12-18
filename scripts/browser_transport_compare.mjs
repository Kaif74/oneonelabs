#!/usr/bin/env node
/** Opt-in loopback browser comparison; never opens an app session or a device. */
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { access, mkdtemp, readFile, rm } from "node:fs/promises";
import { constants } from "node:fs";
import { createRequire } from "node:module";
import { isAbsolute, join } from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import {
  chromeLaunch, collect, connectDevtools, localPort, runControl, stopBrowser,
} from "./browser_audio_loopback.mjs";

const host = "127.0.0.1";
const rate = 48_000;
const frameMs = 20;
const frameBytes = rate * frameMs / 1_000 * 2;
const mode = "synthetic-browser-transport-comparison";
const require = createRequire(import.meta.url);
const help = [
  "CHROMIUM_BIN=/path/to/chromium node scripts/browser_transport_compare.mjs [--pairs=3]",
  "Needs Node/Next WebSocket, FFmpeg with flite, and Python with aiortc 1.17.2.",
  "PYTHON_BIN can select a local, preinstalled Python environment.",
  "Optional: --no-sandbox (only for an already-isolated disposable container).",
  "Exit: 0 measured, 1 failed/inconclusive, 2 usage, 77 missing prerequisite.",
].join("\n");
const html = '<!doctype html><html lang=en><title>OneOne transport fixture</title>' +
  '<button>Run synthetic speech comparison</button><script type=module src=/fixture.js></script></html>';

function speechFixture() {
  // Fixed fictional copy, rendered locally, with no provider or user inputs.
  return execFileSync("ffmpeg", [
    "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
    "flite=voice=slt:text=The fictional reception desk is open from nine until five. Please leave a message after the greeting and we will return your call.",
    "-ac", "1", "-ar", String(rate), "-f", "s16le", "pipe:1",
  ], { timeout: 5_000, maxBuffer: 1_000_000, stdio: ["ignore", "pipe", "pipe"] });
}

function fixtureServer(WebSocketServer, assets, speech, python) {
  const peers = new Set();
  const childEnv = Object.fromEntries(Object.entries(process.env).filter(([name]) =>
    ["PATH", "HOME", "TMPDIR", "TEMP", "SYSTEMROOT", "LANG", "LD_LIBRARY_PATH"].includes(name)));
  function rtcOffer(request, response) {
    const limit = 24_000;
    let body = "";
    request.setEncoding("utf8");
    request.on("data", (part) => {
      body += part;
      if (body.length > limit) request.destroy();
    });
    request.on("end", () => {
      const fail = () => {
        if (!response.writableEnded) response.writeHead(400).end();
      };
      let sdp;
      try {
        ({ sdp } = JSON.parse(body));
        if (typeof sdp !== "string" || !sdp.startsWith("v=0") ||
            sdp.includes("a=candidate:") || peers.size >= 2) return fail();
      } catch {
        return fail();
      }
      const peer = spawn(python, [fileURLToPath(new URL("./browser_transport_rtc.py", import.meta.url))], {
        stdio: ["pipe", "pipe", "ignore"], env: childEnv,
      });
      peers.add(peer);
      const deadline = setTimeout(() => { peer.kill(); fail(); }, 5_000);
      peer.on("close", () => {
        clearTimeout(deadline);
        peers.delete(peer);
        fail();
      });
      peer.on("error", fail);
      peer.stdin.on("error", fail);
      peer.stdin.end(JSON.stringify({ sdp, speech: speech.toString("base64") }) + "\n");
      let output = "";
      peer.stdout.setEncoding("utf8");
      peer.stdout.on("data", (part) => {
        if (response.writableEnded) return;
        output += part;
        if (output.length > limit) {
          peer.kill();
          return fail();
        }
        if (output.includes("\n")) {
          clearTimeout(deadline);
          response.writeHead(200, {
            "Cache-Control": "no-store", "Content-Type": "application/json",
          }).end(output.split("\n", 1)[0]);
        }
      });
    });
  }
  const sockets = new WebSocketServer({ noServer: true, maxPayload: 128 });
  const server = createServer((request, response) => {
    const authority = `${host}:${server.address().port}`;
    if (request.method === "POST" && request.url === "/rtc-offer" &&
        request.headers.host === authority && request.headers.origin === `http://${authority}`) {
      rtcOffer(request, response);
      return;
    }
    const asset = request.method === "GET" && request.headers.host === authority
      ? assets.get(request.url) : null;
    if (!asset) return response.writeHead(404).end();
    response.writeHead(200, {
      "Cache-Control": "no-store",
      "Content-Type": asset.type,
      "Content-Security-Policy": `default-src 'none'; script-src 'self'; connect-src 'self' ws://${authority}; worker-src 'self'`,
      "Permissions-Policy": "microphone=(), camera=(), geolocation=()",
      "X-Content-Type-Options": "nosniff",
    }).end(asset.body);
  });
  // This server doubles as the browser's restricted proxy, but never forwards.
  server.on("connect", (_request, socket) => socket.destroy());
  server.on("upgrade", (request, socket, head) => {
    const authority = `${host}:${server.address().port}`;
    if (request.url !== "/wire" || request.headers.host !== authority ||
        request.headers.origin !== `http://${authority}` || sockets.clients.size >= 1) {
      socket.destroy();
      return;
    }
    sockets.handleUpgrade(request, socket, head, (ws) => sockets.emit("connection", ws));
  });
  sockets.on("connection", (ws) => {
    let timer, offset = 0, state = "ready";
    const clear = () => clearTimeout(timer);
    const sendFrame = () => {
      if (state !== "playing") return;
      if (offset >= speech.length) {
        state = "completed";
        ws.send("completed");
        return;
      }
      ws.send(speech.subarray(offset, offset + frameBytes));
      offset += frameBytes;
      timer = setTimeout(sendFrame, frameMs);
    };
    ws.on("close", clear);
    ws.on("error", clear);
    ws.on("message", (data, binary) => {
      const message = binary ? "" : data.toString();
      if (state === "ready" && message === "reply") {
        state = "playing";
        ws.send("started");
        sendFrame();
      } else if (state === "playing" && message === "interrupt") {
        state = "interrupted";
        clear();
        ws.send("interrupted");
      } else {
        state = "invalid";
        clear();
        ws.close(1003);
      }
    });
  });
  return {
    server,
    close() {
      for (const peer of peers) peer.kill();
      for (const ws of sockets.clients) ws.terminate();
      sockets.close();
      server.closeAllConnections();
      server.close();
    },
  };
}

function report(status, fields) {
  console.log(JSON.stringify({ mode, status, ...fields }, null, 2));
  process.exitCode = { measured: 0, fail: 1, skip: 77 }[status];
}

async function run(binary, WebSocketServer, speech, pairs, noSandbox, python) {
  const control = runControl(65_000);
  const { signal } = control;
  let profile, fixture, browser, devtools, childExit;
  try {
    const asset = (body, type = "text/javascript; charset=utf-8") => ({ body, type });
    const assets = new Map([
      ["/", asset(html, "text/html; charset=utf-8")],
      ["/fixture.js", asset(await readFile(new URL("./browser_transport_compare_fixture.mjs", import.meta.url), { signal }))],
      ["/transport-meter.js", asset(await readFile(new URL("./browser_transport_meter.js", import.meta.url), { signal }))],
      ["/voice-playback.js", asset(await readFile(new URL("../public/voice-playback.js", import.meta.url), { signal }))],
      ["/pairs.json", asset(String(pairs), "application/json")],
    ]);
    profile = await mkdtemp(join(tmpdir(), "oneone-transport-"));
    fixture = fixtureServer(WebSocketServer, assets, speech, python);
    const port = await localPort(fixture.server, signal);
    browser = chromeLaunch(binary, profile, port, noSandbox, [
      "--allow-loopback-in-peer-connection", "--disable-features=WebRtcHideLocalIpsWithMdns",
    ]);
    childExit = new Promise((resolve) => {
      browser.once("exit", resolve);
      browser.once("error", resolve);
    });
    devtools = await connectDevtools(browser, signal);
    const evidence = await collect(devtools, port, signal, 54_000);
    const valid = !evidence.error && evidence.trials?.length === pairs * 2 &&
      evidence.trials.every((trial) => trial.valid);
    report(valid ? "measured" : "fail", {
      fixtureSha256: createHash("sha256").update(speech).digest("hex"),
      sourceRateHz: rate,
      frameMs,
      pairs,
      ...evidence,
    });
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
}

async function main() {
  const args = process.argv.slice(2);
  if (args.length === 1 && args[0] === "--help") {
    console.log(help);
    return;
  }
  if (new Set(args).size !== args.length || args.filter((a) => a.startsWith("--pairs=")).length > 1 ||
      args.some((a) => a !== "--no-sandbox" && !/^--pairs=[1-6]$/.test(a))) {
    console.error(help);
    process.exitCode = 2;
    return;
  }
  const pairs = Number(args.find((a) => a.startsWith("--pairs="))?.slice(8) ?? 3);
  const binary = process.env.CHROMIUM_BIN;
  const python = process.env.PYTHON_BIN ?? "python3";
  let WebSocketServer, speech;
  try {
    if (!binary || !isAbsolute(binary)) throw new Error();
    await access(binary, constants.X_OK);
    ({ WebSocketServer } = require("next/dist/compiled/ws"));
    if (!WebSocketServer || typeof WebSocket !== "function") throw new Error();
    speech = speechFixture();
    execFileSync(python, ["-c", "import aiortc; assert aiortc.__version__ == '1.17.2'"], {
      timeout: 5_000, stdio: "ignore",
    });
  } catch {
    return report("skip", { reason: "Local Chromium, Node/Next WebSocket support, FFmpeg with flite, or Python with aiortc 1.17.2 is unavailable." });
  }
  if (speech.length < rate * 2 * 3 || speech.length % 2) {
    throw new Error("Invalid local synthetic speech fixture.");
  }
  await run(binary, WebSocketServer, speech, pairs, args.includes("--no-sandbox"), python);
}

try {
  await main();
} catch (error) {
  report("fail", { reason: error instanceof Error ? error.message : "Local comparison failed." });
}
