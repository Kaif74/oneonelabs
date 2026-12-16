import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import ts from "typescript";

// Exercise the rendered controls and their callbacks without a DOM or any
// production API credentials. Keep the request contract at the network seam.
const { outputText } = ts.transpileModule(
  readFileSync(new URL("../src/components/shell/agent-topbar.tsx", import.meta.url), "utf8"),
  { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS } }
);

function render(status, { rejection } = {}) {
  const calls = [];
  const refresh = () => calls.push(["refresh"]);
  const jsx = (type, props) => ({ type, props });
  const stubs = {
    "react": {
      useState: (initial) => [initial, () => {}],
      useRef: (current) => ({ current }),
    },
    "react/jsx-runtime": { jsx, jsxs: jsx },
    "next/navigation": { useRouter: () => ({ refresh }) },
    "sonner": {
      toast: {
        success: (...args) => calls.push(["success", ...args]),
        error: (...args) => calls.push(["error", ...args]),
      },
    },
    "@/components/agents/agent-preview": { useAgentPreview: () => ({}) },
    "@/lib/oneone-api": {
      request: async (...args) => {
        calls.push(["request", ...args]);
        if (rejection) throw new Error(rejection);
        return { id: "rel_test" };
      },
      updateAgent: async (...args) => calls.push(["update", ...args]),
    },
  };
  const exports = {};
  new Function("require", "exports", outputText)(
    (id) => stubs[id] ?? new Proxy({}, { get: (_, key) => key }),
    exports
  );
  const root = exports.AgentTopbar({ agent: { id: "agent #1", status }, session: {} });
  const elements = [];
  function collect(node) {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) {
      node.forEach(collect);
      return;
    }
    elements.push(node);
    collect(node.props?.children);
  }
  collect(root);
  return {
    calls,
    control(label) {
      const node = elements.find((element) =>
        [element.props?.children].flat().includes(label) &&
        (element.props.onClick || element.props.onSelect)
      );
      assert.ok(node, "Missing header control: " + label);
      return node.props;
    },
  };
}

const publish = ["request", "/agents/agent%20%231/publish", { method: "POST", body: {} }];

test("the primary control publishes a release without updating status", async () => {
  const { control, calls } = render("draft");
  control("Publish").onClick();
  await setImmediate();
  assert.deepEqual(calls[0], publish);
  assert.deepEqual(calls.map(([action]) => action), ["request", "success", "refresh"]);
});

test("an active agent can republish from either control without a duplicate request", async () => {
  const { control, calls } = render("active");
  assert.equal(control("Publish").disabled, false);
  assert.equal(control("Publish current draft").disabled, false);
  control("Publish current draft").onSelect();
  control("Publish").onClick();
  await setImmediate();
  assert.deepEqual(calls.filter(([action]) => action === "request"), [publish]);
});

test("a denied publish surfaces the API error without claiming success or moving status", async () => {
  const { control, calls } = render("draft", { rejection: "Assign a workspace LLM connection before publishing" });
  control("Publish").onClick();
  await setImmediate();
  assert.deepEqual(calls, [
    publish,
    ["error", "Could not publish the agent", { description: "Assign a workspace LLM connection before publishing" }],
  ]);
});

test("publishing stays paused, and pausing/resuming each use the status endpoint only", async () => {
  const paused = render("paused");
  paused.control("Publish").onClick();
  await setImmediate();
  assert.deepEqual(paused.calls.map(([action]) => action), ["request", "success", "refresh"]);
  assert.match(paused.calls[1][2].description, /still paused/);
  assert.equal(paused.control("Set status to draft").disabled, true);

  paused.control("Resume agent").onSelect();
  await setImmediate();
  assert.deepEqual(paused.calls[3], ["update", "agent #1", { status: "active" }]);

  const active = render("active");
  active.control("Pause agent").onSelect();
  await setImmediate();
  assert.deepEqual(active.calls[0], ["update", "agent #1", { status: "paused" }]);
  assert.ok(!active.calls.some(([action]) => action === "request"));
});
