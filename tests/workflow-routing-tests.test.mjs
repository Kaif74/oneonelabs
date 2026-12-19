import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

function compile(name, requireModule) {
  const source = readFileSync(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
  const js = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const lib = {};
  new Function("require", "exports", js)(requireModule, lib);
  return lib;
}

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

function harness(value) {
  const calls = [];
  const api = { ApiError, async request(path, options) {
    calls.push([path, options]);
    if (value instanceof Error) throw value;
    return value;
  } };
  const simulator = compile("workflow-simulation-client", () => api);
  const client = compile("workflow-routing-tests-client", (name) => name === "./oneone-api" ? api : simulator);
  return { client, calls };
}

const exactRelease = { kind: "published_release", release_id: "rel_exact" };
const good = {
  passed: true, first_divergence: null, simulation: {
    source: "published_release", release_id: "rel_exact", workflow_digest: "a".repeat(64),
    schema_version: 2, status: "end_reached", limit_reason: null, final_node_id: "end",
    turns: [{ turn: 1, start_node_id: "start", active_node_id: "start", end_node_id: "end", waiting_reason: null }],
    transitions: [{ turn: 1, edge_id: "edge_end", from_node_id: "start", to_node_id: "end",
      reason: "always", required_tool_status: null, automatic: true }],
  },
};

test("list discards returned fixtures and create sends exact typed fixtures and expected route", async () => {
  const card = { id: "rt_fixture", name: "Fictional routing test" };
  const input = {
    name: card.name, turns: [{ caller_text: "fictional caller", tool_outcomes: [] }],
    expected_transitions: [{ turn: 1, edge_id: "edge_end", from_node_id: "start", to_node_id: "end" }], expected_end_node_id: "end",
  };
  let { client, calls } = harness([{ ...card, ...input }]);
  assert.deepEqual(await client.listRoutingTests("ag_fixture"), [card]);
  assert.equal(calls[0][0], "/agents/ag_fixture/workflow/routing-tests");
  ({ client, calls } = harness({ ...card, ...input }));
  assert.deepEqual(await client.createRoutingTest("ag_fixture", input), card);
  assert.equal(calls[0][1].method, "POST");
  assert.deepEqual(calls[0][1].body, input);
});

test("saved run sends only the exact version and rejects a mismatched release receipt", async () => {
  let { client, calls } = harness(good);
  assert.deepEqual(await client.runRoutingTest("ag_fixture", "rt_fixture", exactRelease), good);
  assert.equal(calls[0][0], "/agents/ag_fixture/workflow/routing-tests/rt_fixture/run");
  assert.deepEqual(calls[0][1].body, { source: exactRelease });
  ({ client } = harness({ ...good, simulation: { ...good.simulation, release_id: "rel_other" } }));
  await assert.rejects(client.runRoutingTest("ag_fixture", "rt_fixture", exactRelease), /did not confirm/);
});

test("validates a structured first divergence and does not display raw error details", async () => {
  const first_divergence = { edge_index: 0, expected_edge_id: "edge_old", actual_edge_id: "edge_end",
    expected_end_node_id: "old_end", actual_end_node_id: "end",
    expected_transition: { turn: 1, edge_id: "edge_old", from_node_id: "start", to_node_id: "old_end" },
    actual_transition: { turn: 1, edge_id: "edge_end", from_node_id: "start", to_node_id: "end" } };
  let { client } = harness({ ...good, passed: false, first_divergence });
  assert.deepEqual((await client.runRoutingTest("ag_fixture", "rt_fixture", exactRelease)).first_divergence, first_divergence);
  ({ client } = harness({ ...good, first_divergence }));
  await assert.rejects(client.runRoutingTest("ag_fixture", "rt_fixture", exactRelease), /did not confirm/);
  assert.doesNotMatch(client.routingTestErrorMessage(new ApiError("private fixture", 422), "save"), /private fixture/);
});

test("delete addresses only the selected saved test", async () => {
  const { client, calls } = harness({});
  await client.deleteRoutingTest("ag_fixture", "rt_fixture");
  assert.equal(calls[0][0], "/agents/ag_fixture/workflow/routing-tests/rt_fixture");
  assert.equal(calls[0][1].method, "DELETE");
});

test("fixture incompatibility uses exact server message and unrelated details remain hidden", () => {
  const { client } = harness({});
  assert.match(client.routingTestErrorMessage(new ApiError("A fixture tool is not referenced by the selected workflow", 422), "run"), /no longer references a tool/);
  assert.doesNotMatch(client.routingTestErrorMessage(new ApiError("unrelated private 422 details", 422), "run"), /private|no longer references/);
});

test("create and list preserve only the opted-in outcome, not private fixture values", async () => {
  const card = { id: "rt_fixture", name: "Fictional outcome test", expected_terminal_status: "input_exhausted" };
  const input = {
    name: card.name, turns: [{ caller_text: "fictional caller", tool_outcomes: [] }],
    expected_transitions: [], expected_end_node_id: "start",
    expected_terminal_status: "input_exhausted",
  };
  let { client, calls } = harness({ ...input, ...card });
  assert.deepEqual(await client.createRoutingTest("ag_fixture", input), card);
  assert.deepEqual(calls[0][1].body, input);
  ({ client } = harness([{ ...input, ...card }]));
  assert.deepEqual(await client.listRoutingTests("ag_fixture"), [card]);
  ({ client } = harness([{ ...card, expected_terminal_status: "transition_limit" }]));
  await assert.rejects(client.listRoutingTests("ag_fixture"), /invalid saved routing test/);
});

test("a status-only failure cannot be mistaken for a pass or fabricated from the trace", async () => {
  const mismatch = {
    ...good,
    passed: false,
    terminal_mismatch: { expected: "input_exhausted", actual: "end_reached" },
  };
  let { client } = harness(mismatch);
  assert.deepEqual(await client.runRoutingTest("ag_fixture", "rt_fixture", exactRelease), mismatch);
  for (const invalid of [
    { ...mismatch, passed: true },
    { ...mismatch, terminal_mismatch: { expected: "end_reached", actual: "input_exhausted" } },
    { ...mismatch, terminal_mismatch: { expected: "end_reached", actual: "end_reached" } },
    { ...mismatch, terminal_mismatch: { expected: "transition_limit", actual: "end_reached" } },
    { ...mismatch, first_divergence: {
      edge_index: null, expected_edge_id: null, actual_edge_id: null, expected_end_node_id: "old_end",
      actual_end_node_id: "end", expected_transition: null, actual_transition: null,
    } },
  ]) {
    ({ client } = harness(invalid));
    await assert.rejects(client.runRoutingTest("ag_fixture", "rt_fixture", exactRelease), /did not confirm/);
  }
});
