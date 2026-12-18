import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/lib/oneone-api.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText)(exports);

const {
  getConversationTranscript,
  listConversationInboxPage,
  listConversationsPage,
  parseConversationListFilters,
} = exports;
const fixture = {
  id: "fixture-id",
  agent_id: "fixture-agent",
  agent_name: "Fictional agent",
  user_name: "Fictional operator",
  user_email: "fiction@example.invalid",
  channel: "Phone",
  outcome: "Resolved",
  duration_sec: 64,
  cost: 0.08,
  started_at: "2027-12-01T12:00:00Z",
  summary: "A concise fixture",
  sentiment: "positive",
  llm_cost: 0.02,
  tags: ["preview"],
  score: 95,
  evaluation: { task_completion: 100, tone: 92, accuracy: 94 },
};
const transcript = [
  {
    id: "fixture-turn",
    role: "tool",
    text: "Fictional selected detail only",
    time: "0:04",
    tool_name: "fixture tool",
    tool_status: "success",
  },
];
function capture(t, response) {
  const requests = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const request = { url: new URL(url), options };
    requests.push(request);
    return new Response(JSON.stringify(response(request)));
  });
  return requests;
}

test("inbox pages use the summary route and preserve filters, paging and export metadata", async (t) => {
  // Even if a future API accidentally returns a full row, don't put its transcript in page props.
  const requests = capture(t, () => ({
    items: [{ ...fixture, transcript }],
    total: 62,
    offset: 50,
    limit: 50,
  }));
  const filters = parseConversationListFilters({
    page: "2", channel: "Phone", outcome: "Resolved", q: " fixture ", previews: "1", sort: "oldest",
  });
  const page = await listConversationInboxPage(filters, "fixture-agent");
  assert.equal(requests.length, 1);
  const { url, options } = requests[0];
  assert.equal(url.pathname, "/api/v1/conversations/inbox/summaries");
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    limit: "50", offset: "50", include_previews: "true", sort_order: "oldest",
    agent_id: "fixture-agent", q: "fixture", channel: "Phone", outcome: "Resolved",
  });
  assert.equal(options.cache, "no-store");
  assert.deepEqual([page.total, page.offset, page.limit], [62, 50, 50]);
  const [row] = page.items;
  assert.equal(row.userEmail, fixture.user_email);
  assert.equal(row.summary, fixture.summary);
  assert.equal(row.llmCost, fixture.llm_cost);
  assert.deepEqual(row.tags, ["preview"]);
  assert.deepEqual(row.evaluation, { taskCompletion: 100, tone: 92, accuracy: 94 });
  assert.equal(Object.hasOwn(row, "transcript"), false);
});

test("legacy lists and authorized selected-detail requests still decode the full transcript", async (t) => {
  const requests = capture(t, ({ url }) => ({
    ...(url.pathname === "/api/v1/conversations"
      ? { items: [{ ...fixture, transcript }], total: 1, limit: 50, offset: 0 }
      : { ...fixture, transcript }),
  }));
  const filters = parseConversationListFilters({});
  const page = await listConversationsPage(filters);
  assert.equal(requests[0].url.pathname, "/api/v1/conversations");
  const selected = await getConversationTranscript(fixture.id);
  assert.equal(requests[1].url.pathname, "/api/v1/conversations/fixture-id");
  assert.deepEqual(selected, page.items[0].transcript);
  assert.deepEqual(selected, [{
    id: "fixture-turn", role: "tool", text: transcript[0].text, time: "0:04",
    toolName: "fixture tool", toolStatus: "success",
  }]);
});

test("selected transcript refuses a response for a different conversation", async (t) => {
  capture(t, () => ({ ...fixture, transcript }));
  await assert.rejects(getConversationTranscript("other-id"), { status: 502 });
});
