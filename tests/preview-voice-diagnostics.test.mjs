import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../src/lib/preview-voice-diagnostics.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } });
const helpers = {};
new Function("exports", outputText)(helpers);
const { voiceCause, causeText, closeHint, voiceEngineLabel } = helpers;

test("only known codes or complete legacy messages produce a voice cause", () => {
  assert.equal(voiceCause("stt_failed", "PRIVATE_DETAIL"), "stt_failed");
  assert.equal(voiceCause(undefined, "Speech synthesis failed"), "tts_failed");
  for (const unexpected of ["PRIVATE_DETAIL", "constructor", "__proto__", {}, null]) {
    assert.equal(voiceCause(unexpected, "Speech synthesis failed: PRIVATE_DETAIL"), undefined);
  }
  assert.match(causeText("tts_failed"), /synthesis request failed/i);
});

test("a close code does not invent a failed stage or echo arbitrary data", () => {
  assert.equal(closeHint(1006), undefined);
  assert.equal(closeHint(1000), undefined);
  assert.match(closeHint(4403), /access and voice setup/);
  assert.match(closeHint(1013), /Try again shortly/);
});

test("negotiated engines resolve to display labels, never arbitrary provider names", () => {
  assert.equal(voiceEngineLabel("deepgram-nova-2-phonecall"), "Deepgram Nova 2");
  assert.equal(voiceEngineLabel("deepgram-nova-3-PRIVATE_DETAIL"), "Deepgram Nova 3");
  assert.equal(voiceEngineLabel("deepgram-aura-2"), "Deepgram Aura 2");
  assert.equal(voiceEngineLabel("ffmpeg-flite"), "local Flite");
  assert.equal(voiceEngineLabel("PRIVATE_DETAIL"), "unidentified engine");
});
