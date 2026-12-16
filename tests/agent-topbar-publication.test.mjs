import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import ts from "typescript";

// Exercise the rendered controls and their callbacks without a DOM or any
// production API credentials. Keep the request contract at the network seam.
function compile(path) {
  return ts.transpileModule(
    readFileSync(new URL("../src/" + path, import.meta.url), "utf8"),
    { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS } }
  ).outputText;
}

const topbar = compile("components/shell/agent-topbar.tsx");
const panel = compile("components/versions/publication-panel.tsx");
const publication = compile("lib/agent-publication.ts");

function loadModule(source, stubs) {
  const exports = {};
  new Function("require", "exports", source)(
    (id) => stubs[id] ?? new Proxy({}, { get: (_, key) => key }),
    exports
  );
  return exports;
}

function render(status, { rejection, listReleases = () => [] } = {}) {
  const calls = [];
  const refresh = () => calls.push(["refresh"]);
  const jsx = (type, props) => ({ type, props });
  const api = {
    request: async (...args) => {
      calls.push(["request", ...args]);
      if (args[0].endsWith("/releases")) return listReleases(args[0]);
      if (rejection) throw new Error(rejection);
      return { id: "rel_test" };
    },
    updateAgent: async (...args) => calls.push(["update", ...args]),
  };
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
    "@/lib/oneone-api": api,
    "@/lib/agent-publication": loadModule(publication, { "./oneone-api": api }),
  };
  const exports = loadModule(topbar, stubs);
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
    mountHistory(agentId = "agent #1") {
      // Preserve a mounted panel's state across draws, just as router.refresh
      // does. Run its subscription effect only once, never on header click.
      const states = [], refs = [];
      let stateIndex, refIndex, effect, cleanup, mounted = false;
      const { PublicationPanel } = loadModule(panel, {
        ...stubs,
        react: {
          useState(initial) {
            const index = stateIndex++;
            if (!(index in states)) states[index] = initial;
            return [states[index], (value) => { states[index] = value; }];
          },
          useRef(current) {
            return refs[refIndex++] ??= { current };
          },
          useCallback: (fn) => fn,
          useEffect(fn) {
            if (!mounted) effect = fn;
          },
        },
      });
      function draw() {
        stateIndex = refIndex = 0;
        const tree = PublicationPanel({ agentId });
        if (!mounted) {
          mounted = true;
          cleanup = effect();
        }
        return tree;
      }
      function text(node) {
        if (Array.isArray(node)) return node.map(text).join(" ");
        if (typeof node === "string" || typeof node === "number") return String(node);
        return node?.props ? text(node.props.children) : "";
      }
      function find(node, label) {
        if (Array.isArray(node)) return node.map((item) => find(item, label)).find(Boolean);
        if (node?.props?.onClick && node.props.children === label) return node;
        return node?.props && find(node.props.children, label);
      }
      draw();
      return {
        read: () => text(draw()),
        click(label) {
          const item = find(draw(), label);
          assert.ok(item, "Missing publication panel control: " + label);
          item.props.onClick();
        },
        dispose: () => cleanup(),
      };
    },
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


const release = (id) => ({ id, digest: "example-digest", created_at: "2026-01-01T00:00:00Z" });

test("header publication refreshes already-mounted Versions history even when an older load is still running", async () => {
  let resolveOlder;
  const older = new Promise((resolve) => { resolveOlder = resolve; });
  let loads = 0;
  const app = render("active", { listReleases: () => ++loads === 1 ? older : [release("rel_new"), release("rel_old")] });
  const history = app.mountHistory();
  assert.match(history.read(), /Loading releases/);

  app.control("Publish").onClick();
  await setImmediate();
  assert.match(history.read(), /Current release: rel_new/);
  assert.equal(loads, 2);

  resolveOlder([release("rel_old")]);
  await setImmediate();
  assert.match(history.read(), /Current release: rel_new/);
  history.dispose();
});

test("a failed post-publish history refresh hides stale data and offers retry", async () => {
  let result = "rel_old";
  const app = render("active", { listReleases: () => {
    if (result === "error") throw new Error("Network unavailable");
    return [release(result)];
  } });
  const history = app.mountHistory();
  await setImmediate();
  assert.match(history.read(), /Current release: rel_old/);

  result = "error";
  app.control("Publish current draft").onSelect();
  await setImmediate();
  assert.doesNotMatch(history.read(), /Current release: rel_old/);
  assert.match(history.read(), /Could not load releases/);

  result = "rel_new";
  history.click("Retry release history");
  await setImmediate();
  assert.match(history.read(), /Current release: rel_new/);
  history.dispose();
});
