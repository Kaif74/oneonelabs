import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../src/lib/preview-model.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
});
const exports = {};
new Function("exports", outputText)(exports);
const { previewModelText, previewModelSetup, safePreviewModel } = exports;

test("missing or broken LLM assignment clears a formerly configured model", () => {
  for (const code of ["llm_missing", "llm_unavailable", "llm_unconfigured"]) {
    for (const llm_model of [null, "Old default Qwen"]) {
      const setup = previewModelSetup({ ready: false, llm_model, code });
      assert.equal(setup.model, null);
      assert.equal(setup.voiceReady, false);
      assert.equal(previewModelText(setup, null), "Text model unavailable");
    }
  }
});

test("speech readiness remains separate from the resolved text configuration", () => {
  for (const code of ["speech_missing", "audio_disabled", "tts_unavailable"]) {
    const setup = previewModelSetup({ ready: false, llm_model: "lab/alpha-8b", code });
    assert.equal(setup.voiceReady, false);
    assert.equal(setup.modelUnavailable, false);
    assert.equal(previewModelText(setup, null), "Configured text model: lab/alpha-8b");
  }
});

test("configured readiness must not claim the model was requested by a reply", () => {
  const setup = previewModelSetup({ ready: true, llm_model: "lab/alpha-8b", code: null });
  assert.equal(previewModelText(setup, null), "Configured text model: lab/alpha-8b");
  assert.equal(previewModelText(setup, "different/beta"), "Requested for last reply: different/beta");
  assert.equal(previewModelText({ kind: "failed" }, null), "Preview model not confirmed");
});

test("unknown and credential-like model values are never shown", () => {
  for (const name of [
    null, undefined, {}, "", "https://example.invalid", "raw\nerror",
    "Bearer very-private", "sk-synthetic-opaque-credential", "a".repeat(101),
  ]) assert.equal(safePreviewModel(name), null, String(name));
  assert.equal(safePreviewModel("  hf-repo/Qwen3-8B:fp16  "), "hf-repo/Qwen3-8B:fp16");
});
