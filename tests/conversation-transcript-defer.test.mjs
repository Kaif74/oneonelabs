import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/lib/conversation-transcripts.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText)(exports);
const { deferOffscreenConversationTranscripts } = exports;
const item = (id, transcript) => ({
  id, transcript, summary: "Summary " + id, userEmail: "fixture@example.invalid",
  evaluation: { tone: 80 }, outcome: "Resolved",
});
const page = (items) => ({ items, total: 120, limit: 50, offset: 50 });

test("initial selection and metadata stay ready; only offscreen transcript bodies are removed", () => {
  const first = item("first", [{ text: "first transcript" }]);
  const secondary = item("second", [{ text: "offscreen text" }]);
  const empty = item("empty", []);
  const original = page([first, secondary, empty]);
  const projected = deferOffscreenConversationTranscripts(original);

  assert.equal(projected.items[0], first);
  assert.equal(projected.items[2], empty);
  assert.deepEqual(projected.deferredTranscriptIds, ["second"]);
  assert.deepEqual(projected.items[1], { ...secondary, transcript: [] });
  assert.deepEqual(secondary.transcript, [{ text: "offscreen text" }]);
  assert.equal(projected.items[1].evaluation, secondary.evaluation);
  assert.equal(projected.total, 120);
  assert.equal(projected.limit, 50);
  assert.equal(projected.offset, 50);
});

test("true empty transcripts need no future request, including an empty first selection", () => {
  const original = page([item("empty-first", []), item("later", [])]);
  assert.equal(deferOffscreenConversationTranscripts(original), original);
  const blank = page([]);
  assert.equal(deferOffscreenConversationTranscripts(blank), blank);
  const mixed = deferOffscreenConversationTranscripts(page([item("empty-first", []), item("later", [{ text: "later body" }])]));
  assert.deepEqual(mixed.deferredTranscriptIds, ["later"]);
  assert.deepEqual(mixed.items[0].transcript, []);
});

test("only this page’s first item is eager after a filter or pagination change", () => {
  const nextPage = { ...page([item("third", ["three"]), item("first", ["previous first"])]), offset: 100 };
  const projected = deferOffscreenConversationTranscripts(nextPage);
  assert.deepEqual(projected.items[0].transcript, ["three"]);
  assert.deepEqual(projected.deferredTranscriptIds, ["first"]);
});
