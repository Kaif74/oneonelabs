import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../src/lib/workflow-simulation-client.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

function harness(response) {
  const calls = [];
  const client = {};
  const request = async (path, options) => {
    calls.push([path, options]);
    if (response instanceof Error) throw response;
    return response;
  };
  new Function("require", "exports", js)(() => ({ request, ApiError }), client);
  return { client, calls };
}

const draft = { kind: "saved_draft" };
const release = { kind: "published_release", release_id: "rel_1234567890abcdef" };
const scalar = (kind = "text", value = "") => ({ kind, value });
const outcome = (extra = {}) => ({ id: 2, tool: "check_availability", status: "success", shape: "none", scalar: scalar(), fields: [], ...extra });
const turn = (outcomes = [], callerText = "") => ({ id: 1, callerText, outcomes });
const receipt = (source = draft) => ({
  source: source.kind, release_id: source.release_id ?? null, workflow_digest: "a".repeat(64), schema_version: 2,
  status: "input_exhausted", limit_reason: null, final_node_id: "wait",
  turns: [{ turn: 1, start_node_id: "start", active_node_id: "wait", end_node_id: "wait", waiting_reason: "awaiting_caller" }],
  transitions: [{ turn: 1, edge_id: "edge-a", from_node_id: "start", to_node_id: "wait",
    reason: "caller_text", required_tool_status: null, automatic: true }],
});

test("the simulator is exclusive to interactive owners and admins", () => {
  const { client } = harness();
  for (const role of ["owner", "admin"]) {
    assert.equal(client.canUseWorkflowSimulator({ role, authMode: "session" }), true);
    assert.equal(client.canUseWorkflowSimulator({ role, authMode: "api_key" }), false);
  }
  for (const role of ["member", "viewer", "unknown"]) {
    assert.equal(client.canUseWorkflowSimulator({ role, authMode: "session" }), false);
  }
  assert.equal(client.canUseWorkflowSimulator(null), false);
});

test("only source and typed fixtures are sent, not graph, credentials, or an implicit release", async () => {
  const { client, calls } = harness(receipt());
  const body = client.buildSimulationRequest(draft, [
    turn([outcome({ shape: "fields", fields: [
      { id: 4, path: "slots.count", scalar: scalar("number", "2") },
      { id: 5, path: "bookable", scalar: scalar("boolean", "false") },
      { id: 6, path: "note", scalar: scalar("text", "demo") },
      { id: 7, path: "__proto__", scalar: scalar("null") },
    ] }), outcome({ id: 8, status: "error", shape: "scalar", scalar: scalar("text", "") })], "fictional caller"),
  ]);
  assert.equal(Object.hasOwn(body.turns[0].tool_outcomes[0].result, "__proto__"), true);
  assert.equal(JSON.stringify(body.turns[0].tool_outcomes[0].result),
    '{"slots.count":2,"bookable":false,"note":"demo","__proto__":null}');
  assert.equal(body.turns[0].tool_outcomes[1].result, "");
  await client.simulateSavedWorkflow("ag #demo", body);
  assert.deepEqual(calls, [["/agents/ag%20%23demo/workflow/simulate", { method: "POST", body, timeoutMs: 12_000 }]]);
  assert.deepEqual(body.source, { kind: "saved_draft" });
  assert.equal(body.turns[0].caller_text, "fictional caller");
});

test("validation rejects overlapping, duplicate, malformed or oversized fixtures before sending", () => {
  const { client, calls } = harness();
  const fields = (paths) => paths.map((path, id) => ({ id, path, scalar: scalar() }));
  const attempt = (items) => client.buildSimulationRequest(draft, items);
  assert.throws(() => attempt([turn([outcome({ tool: "bad tool" })])]), /exact tool name/);
  assert.throws(() => attempt([turn([outcome({ tool: "t".repeat(65) })])]), /up to 64/);
  for (const testPaths of [["slots", "slots.count"], ["slots.count", "slots"], ["same", "same"]]) {
    assert.throws(() => attempt([turn([outcome({ shape: "fields", fields: fields(testPaths) })])]), /overlap/);
  }
  assert.throws(() => attempt([turn([outcome({ shape: "fields", fields: fields(["x.y.z.a.b"]) })])]), /four segments/);
  for (const value of [" ", "1e100", "Infinity", "0x10", "1_0"]) {
    assert.throws(() => attempt([turn([outcome({ shape: "scalar", scalar: scalar("number", value) })])]), /finite number/);
  }
  assert.throws(() => attempt(Array.from({ length: 9 }, () => turn())), /1–8/);
  assert.throws(() => attempt([turn([], "x".repeat(501))]), /500/);
  assert.throws(() => attempt([turn(Array.from({ length: 7 }, () => outcome()))]), /six/);
  assert.throws(() => attempt(Array.from({ length: 8 }, () => turn(Array.from({ length: 6 }, () => outcome({
    shape: "fields", fields: Array.from({ length: 12 }, (_, id) => ({ id, path: `item.${id}`, scalar: scalar("text", "x".repeat(240)) })),
  }))))), /too large/);
  assert.equal(calls.length, 0);
});

test("published routing requires an explicitly selected release and rejects opaque or mismatched receipts", async () => {
  const { client, calls } = harness(receipt(release));
  assert.throws(() => client.buildSimulationRequest({kind:"published_release", release_id:""}, [turn()]), /exact published release/);
  const body = client.buildSimulationRequest(release, [turn()]);
  assert.equal((await client.simulateSavedWorkflow("ag", body)).release_id, release.release_id);
  assert.deepEqual(calls[0][1].body.source, release);
  for (const wrong of [null, "other_release", "opaque:abcdef123456abcdef123456"]) {
    const { client: other } = harness({ ...receipt(release), release_id: wrong });
    await assert.rejects(other.simulateSavedWorkflow("ag", body), /confirm the exact workflow/);
  }
});

test("unknown routing enums or unexpected IDs cannot appear as a verified structural trace", async () => {
  for (const scenario of [
    { ...receipt(), status: "success" },
    { ...receipt(), workflow_digest: "short" },
    { ...receipt(), transitions: [{ ...receipt().transitions[0], from_node_id: "secret path!" }] },
    { ...receipt(), transitions: [{ ...receipt().transitions[0], from_node_id: "node_1234567890" }] },
    { ...receipt(), turns: [{ ...receipt().turns[0], waiting_reason: "sensitive payload" }] },
    { ...receipt(), source: "published_release" },
  ]) {
    const { client } = harness(scenario);
    await assert.rejects(client.simulateSavedWorkflow("ag", client.buildSimulationRequest(draft, [turn()])), /confirm the exact workflow/);
  }
});

test("masked structural IDs are accepted without changing the exact authorized release ID", async () => {
  const masked = "opaque:abcdef0123456789abcdef01";
  const { client } = harness({ ...receipt(release), final_node_id: masked,
    transitions: [{ ...receipt(release).transitions[0], edge_id: masked }] });
  const result = await client.simulateSavedWorkflow("ag", client.buildSimulationRequest(release, [turn()]));
  assert.equal(result.final_node_id, masked);
  assert.equal(result.release_id, release.release_id);
});

test("input exhausted cannot omit a submitted fixture turn", async () => {
  const { client } = harness(receipt());
  await assert.rejects(client.simulateSavedWorkflow("ag", client.buildSimulationRequest(draft, [turn(), turn()])),
    /confirm the exact workflow/);
});

test("server and local errors are actionable without echoing untrusted text", () => {
  const { client } = harness();
  const raw = "secret synthetic caller text";
  assert.match(client.simulationErrorMessage(new ApiError(raw, 422)), /rejected the simulation/);
  assert.match(client.simulationErrorMessage(new ApiError(raw, 403)), /owners and admins/);
  assert.match(client.simulationErrorMessage(new ApiError(raw, 408)), /timed out/);
  assert.match(client.simulationErrorMessage(new ApiError("Saved workflow not found", 404)), /save a workflow separately/i);
  assert.match(client.simulationErrorMessage(new ApiError("A fixture tool is not referenced by the selected workflow", 422)), /exact name/);
  assert.ok(!client.simulationErrorMessage(new ApiError(raw, 500)).includes(raw));
});

