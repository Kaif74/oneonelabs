import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/lib/workflow-draft.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText)(exports);

const {
  createWorkflowDraftTracker,
  createWorkflowEditor,
  workflowEditorFor,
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
    instructions: { opaque: true },
    prompt: "  ",
    message: "  Legacy message  ",
    description: "Fallback description",
    nested: { extra: ["keep"] },
  };
  assert.equal(readWorkflowStepInstructions(config), "  Legacy message  ");
  assert.equal(readWorkflowStepInstructions({ description: "Description only" }), "Description only");
  assert.equal(readWorkflowStepInstructions({ instructions: 42, prompt: "fallback" }), "42");
  assert.equal(readWorkflowStepInstructions({ instructions: false, prompt: 0 }), "0");
  assert.deepEqual(writeWorkflowStepInstructions({ instructions: 42, prompt: 0, message: true }, ""), {
    message: true,
  });
  const updated = writeWorkflowStepInstructions(config, "Next prompt");
  assert.deepEqual(updated, { ...config, instructions: "Next prompt" });
  assert.equal(readWorkflowStepInstructions(updated), "Next prompt");
  const cleared = writeWorkflowStepInstructions(updated, "");
  assert.equal(readWorkflowStepInstructions(cleared), "");
  assert.deepEqual(cleared, { prompt: "  ", nested: { extra: ["keep"] } });
  assert.deepEqual(writeWorkflowStepInstructions({ instructions: { opaque: true }, prompt: "Legacy" }, ""), {
    instructions: { opaque: true },
  });
  assert.equal(readWorkflowStepInstructions(writeWorkflowStepInstructions({}, "  ")), "  ");
  assert.deepEqual(writeWorkflowStepInstructions(config, "  "), {
    instructions: { opaque: true }, prompt: "  ", nested: { extra: ["keep"] },
  });
});

test("legacy Tool names show without migration, intentional clearing does not restore one", () => {
  const config = { name: "  check_balance  ", arbitrary: { keep: 1 } };
  assert.equal(readWorkflowStepTool(config), "check_balance");
  assert.equal(readWorkflowStepTool({ ...config, tool: "lookup" }), "lookup");
  assert.equal(readWorkflowStepTool({ name: 7, tool: true }), "7");
  assert.deepEqual(writeWorkflowStepTool({ name: 7, tool: true }, ""), { tool: true });
  assert.deepEqual(writeWorkflowStepTool(config, "lookup"), { ...config, tool: "lookup" });
  assert.deepEqual(writeWorkflowStepTool(config, ""), { arbitrary: { keep: 1 } });
  assert.deepEqual(writeWorkflowStepTool({ tool: { opaque: true }, name: "lookup" }, ""), {
    tool: { opaque: true },
  });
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

test("a fresh load invalidates the prior generation and write ticket", () => {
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

test("dirty draft and active PUT survive navigation without a second same-scope write", async (t) => {
  const windows = new Map();
  const fakeWindow = {
    addEventListener(event, callback) { windows.set(event, callback); },
    removeEventListener(event) { windows.delete(event); },
  };
  const original = globalThis.window;
  globalThis.window = fakeWindow;
  t.after(() => { if (original === undefined) delete globalThis.window; else globalThis.window = original; });
  const editor = workflowEditorFor("user-a/workspace-a/agent-a");
  const onLeave = editor.subscribe(() => {});
  const base = { nodes: [{ instruction: "first" }], edges: [], schemaVersion: 2 };
  await editor.load(async () => base);
  editor.edit((current) => ({ ...current, nodes: [{ instruction: "edited first" }] }));
  const gate = Promise.withResolvers();
  const originalSave = editor.save((draft) => {
    assert.equal(draft.nodes[0].instruction, "edited first");
    return gate.promise;
  });
  editor.edit((draft) => ({ ...draft, nodes: [{ instruction: "latest" }], edges: [{ id: "new" }] }));
  onLeave();
  assert.ok(windows.has("beforeunload"));
  const returnEvent = { preventDefault() { this.prevented = true; } };
  windows.get("beforeunload")(returnEvent);
  assert.equal(returnEvent.prevented, true);

  const reopened = workflowEditorFor("user-a/workspace-a/agent-a");
  assert.equal(reopened, editor);
  await reopened.load(() => { throw Error("Cannot reload a dirty workflow"); });
  assert.equal(reopened.getSnapshot().workflow.nodes[0].instruction, "latest");
  assert.deepEqual(await reopened.save(() => { throw Error("Duplicate PUT"); }), { kind: "ignored" });

  const other = workflowEditorFor("user-b/workspace-b/agent-a");
  assert.notEqual(other, editor);
  assert.equal(other.getSnapshot().workflow, null);
  gate.resolve({ ...base, schemaVersion: 3 });
  assert.equal((await originalSave).kind, "edited");
  assert.equal(reopened.getSnapshot().dirty, true);
  assert.equal(reopened.getSnapshot().workflow.schemaVersion, 3);
  assert.deepEqual(reopened.getSnapshot().workflow.edges, [{ id: "new" }]);
  assert.equal((await reopened.save(async (draft) => draft)).kind, "saved");
  assert.equal(reopened.getSnapshot().dirty, false);
  assert.equal(windows.has("beforeunload"), false);
});

test("failed save retries the current graph instead of calling load", async () => {
  const editor = createWorkflowEditor();
  const base = { nodes: [], edges: [] };
  await editor.load(async () => base);
  editor.edit((state) => ({ ...state, nodes: ["version one"] }));
  assert.deepEqual(await editor.save(async () => { throw new Error("network"); }), {
    kind: "failed", message: "network",
  });
  assert.equal(editor.getSnapshot().error.kind, "save");
  editor.edit((state) => ({ ...state, nodes: ["still here"] }));
  const retried = await editor.save(async (state) => state);
  assert.equal(retried.kind, "saved");
  assert.deepEqual(retried.workflow.nodes, ["still here"]);
  assert.equal(editor.getSnapshot().error, null);
});

test("a conflicting save retains nodes, edges and baseline revision and blocks a blind retry", async () => {
  const editor = createWorkflowEditor();
  const original = { revision: 1, nodes: ["original"], edges: ["old edge"] };
  await editor.load(async () => original);
  editor.edit((draft) => ({ ...draft, nodes: ["my edit"], edges: ["my edge"] }));
  const local = editor.getSnapshot().workflow;
  const cause = new Error("Newer revision");
  const failure = await editor.save(async () => { throw cause; }, (error) => error === cause);
  assert.deepEqual(failure, { kind: "conflict", message: "Newer revision" });
  assert.equal(editor.getSnapshot().workflow, local);
  assert.equal(editor.getSnapshot().dirty, true);
  assert.equal(editor.getSnapshot().saving, false);
  assert.equal(editor.getSnapshot().error.kind, "conflict");
  const ignored = await editor.save(async () => assert.fail("must not send a stale retry"));
  assert.equal(ignored.kind, "ignored");
  await editor.load(async () => assert.fail("soft navigation must not erase a conflicted draft"));
  assert.equal(editor.getSnapshot().workflow, local);
});

test("discarding requires a successful read and cannot remove edits made while waiting", async () => {
  const editor = createWorkflowEditor();
  await editor.load(async () => ({ revision: 1, nodes: [], edges: [] }));
  editor.edit((draft) => ({ ...draft, nodes: ["mine"] }));
  await editor.save(async () => { throw new Error("conflict"); }, () => true);
  await assert.rejects(() => editor.discardConflict(async () => { throw new Error("offline"); }));
  assert.deepEqual(editor.getSnapshot().workflow.nodes, ["mine"]);
  let accept;
  const pending = editor.discardConflict(() => new Promise((resolve) => { accept = resolve; }));
  editor.edit((draft) => ({ ...draft, nodes: ["newer edit"] }));
  const latest = { revision: 2, nodes: ["saved remote"], edges: [] };
  accept(latest);
  assert.equal(await pending, false);
  assert.deepEqual(editor.getSnapshot().workflow.nodes, ["newer edit"]);
  assert.equal(await editor.discardConflict(async () => latest), true);
  assert.deepEqual(editor.getSnapshot().workflow, latest);
  assert.equal(editor.getSnapshot().dirty, false);
  assert.equal(editor.getSnapshot().error, null);
});

test("new local edits after an earlier accepted save use its new server revision", async () => {
  const editor = createWorkflowEditor();
  await editor.load(async () => ({ revision: 4, nodes: ["baseline"], edges: [] }));
  editor.edit((draft) => ({ ...draft, nodes: ["first edit"] }));
  let accept;
  const save = editor.save((sent) => {
    assert.equal(sent.revision, 4);
    return new Promise((resolve) => { accept = resolve; });
  });
  editor.edit((draft) => ({ ...draft, nodes: ["another edit"] }));
  accept({ revision: 5, nodes: ["first edit"], edges: [] });
  assert.equal((await save).kind, "edited");
  await editor.save(async (sent) => {
    assert.equal(sent.revision, 5);
    assert.deepEqual(sent.nodes, ["another edit"]);
    return { ...sent, revision: 6 };
  });
  assert.equal(editor.getSnapshot().workflow.revision, 6);
});
