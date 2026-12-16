import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/lib/workflow-draft.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } },
).outputText)(exports);

const {
  createWorkflowDraftTracker,
  readWorkflowStepInstructions,
  writeWorkflowStepInstructions,
  readWorkflowStepTool,
  writeWorkflowStepTool,
} = exports;

test("new Agent steps expose empty guidance and save changes as canonical instructions", () => {
  const config = { metadata: { variable: "kept" }, completion: { type: "always" } };
  assert.equal(readWorkflowStepInstructions(config), "");
  const updated = writeWorkflowStepInstructions(config, "Use this guidance");
  assert.equal(readWorkflowStepInstructions(updated), "Use this guidance");
  assert.deepEqual(updated, { ...config, instructions: "Use this guidance" });
  assert.equal(Object.hasOwn(config, "instructions"), false);
  assert.deepEqual(writeWorkflowStepInstructions(updated, ""), config);
});

test("read precedence matches backend legacy fallback and preserves opaque config", () => {
  const config = {
    instructions: 42,
    prompt: "  ",
    message: "  Legacy message  ",
    description: "Fallback description",
    nested: { extra: ["keep"] },
  };
  assert.equal(readWorkflowStepInstructions(config), "  Legacy message  ");
  assert.equal(readWorkflowStepInstructions({ description: "Description only" }), "Description only");
  const updated = writeWorkflowStepInstructions(config, "Next prompt");
  assert.deepEqual(updated, { ...config, instructions: "Next prompt" });
  assert.equal(readWorkflowStepInstructions(updated), "Next prompt");
  const cleared = writeWorkflowStepInstructions(updated, "");
  assert.equal(readWorkflowStepInstructions(cleared), "");
  assert.deepEqual(cleared, { prompt: "  ", nested: { extra: ["keep"] } });
  assert.deepEqual(writeWorkflowStepInstructions({ prompt: { opaque: true } }, ""), {
    prompt: { opaque: true },
  });
  assert.equal(readWorkflowStepInstructions(writeWorkflowStepInstructions(config, "  ")), "  ");
});

test("legacy Tool names show without migration, intentional clearing does not restore one", () => {
  const config = { name: "  check_balance  ", arbitrary: { keep: 1 } };
  assert.equal(readWorkflowStepTool(config), "check_balance");
  assert.equal(readWorkflowStepTool({ ...config, tool: "lookup" }), "lookup");
  assert.deepEqual(writeWorkflowStepTool(config, "lookup"), { ...config, tool: "lookup" });
  assert.deepEqual(writeWorkflowStepTool(config, ""), { arbitrary: { keep: 1 } });
  assert.deepEqual(config, { name: "  check_balance  ", arbitrary: { keep: 1 } });
});

test("a late save cannot mark a newer revision as saved; resubmitting gets a fresh ticket", () => {
  const tracker = createWorkflowDraftTracker();
  tracker.reset();
  tracker.edit();
  const first = tracker.beginSave();
  assert.ok(first);
  assert.equal(tracker.beginSave(), null);
  tracker.edit();
  assert.equal(tracker.finishSave(first), "edited");
  const second = tracker.beginSave();
  assert.ok(second);
  assert.notEqual(first, second);
  assert.equal(tracker.finishSave(second), "current");
});

test("load restart or leaving the editor invalidates the prior draft and any pending save", () => {
  const tracker = createWorkflowDraftTracker();
  const earlierLoad = tracker.reset();
  const oldSave = tracker.beginSave();
  const activeLoad = tracker.reset();
  assert.equal(tracker.isGeneration(earlierLoad), false);
  assert.equal(tracker.isGeneration(activeLoad), true);
  assert.equal(tracker.finishSave(oldSave), "superseded");
  const newSave = tracker.beginSave();
  assert.equal(tracker.finishSave(newSave), "current");
});

