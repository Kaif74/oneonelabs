import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const jsx = (type, props) => ({ type, props });
const hooks = {
  createContext: () => ({ Provider: "preview-context" }),
  useState: (initial) => [initial, () => {}],
  useRef: (current) => ({ current }),
  useEffect: () => {},
  useLayoutEffect: () => {},
};

function load(path, stubs = {}) {
  const source = readFileSync(new URL("../src/" + path, import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  });
  const exports = {};
  new Function("require", "exports", outputText)((id) => {
    if (id === "react/jsx-runtime") return { jsx, jsxs: jsx };
    if (id === "react") return stubs.react ?? hooks;
    if (id === "@/lib/preview-model") return load("lib/preview-model.ts");
    return stubs[id] ?? new Proxy({}, { get: (_, key) => key });
  }, exports);
  return exports;
}

function find(node, matches) {
  if (Array.isArray(node)) return node.map((value) => find(value, matches)).find(Boolean);
  if (!node?.props) return undefined;
  return matches(node) ? node : find(node.props.children, matches);
}

function content(node) {
  if (Array.isArray(node)) return node.map(content).join("");
  return typeof node === "string" ? node : content(node?.props?.children ?? []);
}

test("both preview starts are unavailable to viewers or unknown roles without restricting members", async () => {
  const agent = { id: "agent_fixture", name: "Fixture" };
  const { AgentPreviewProvider } = load("components/agents/agent-preview.tsx");
  for (const [role, allowed] of [
    ["viewer", false], ["unknown", false], [undefined, false],
    ["member", true], ["admin", true], ["owner", true],
  ]) {
    const { default: AgentLayout } = load("app/(agent)/agents/[agentId]/layout.tsx", {
      "@/components/agents/agent-preview": { AgentPreviewProvider },
      "@/lib/oneone-api-server": {
        requireServerAuthSession: async () => ({ role, user: { id: "u" }, workspace: { id: "w" } }),
        getServerAgent: async () => agent,
        getNavigationDirectory: async () => [],
      },
    });
    const tree = await AgentLayout({ children: null, params: Promise.resolve({ agentId: agent.id }) });
    const provider = find(tree, (node) => node.type === AgentPreviewProvider);
    assert.equal(provider?.props.canStartPreview, allowed, String(role));
    const preview = AgentPreviewProvider(provider.props);
    assert.equal(Boolean(find(preview, (node) => node.props["aria-label"] === "Preview mode")), allowed, String(role));
    assert.equal(content(preview).includes("Start text preview"), allowed, String(role));
    assert.equal(content(preview).includes("Preview model not confirmed"), allowed, String(role));
    assert.equal(content(preview).includes("your workspace role can’t start a preview"), !allowed, String(role));
  }
});


test("the agent layout does not fetch agent data before the session gate succeeds", async () => {
  const denied = new Error("redirect from the auth guard");
  let agentReads = 0;
  const { default: AgentLayout } = load("app/(agent)/agents/[agentId]/layout.tsx", {
    "@/lib/oneone-api-server": {
      requireServerAuthSession: async () => { throw denied; },
      getServerAgent: async () => { agentReads++; },
    },
  });
  await assert.rejects(
    AgentLayout({ children: null, params: Promise.resolve({ agentId: "fixture" }) }),
    (err) => err === denied,
  );
  assert.equal(agentReads, 0);
});

test("a denied role immediately loses controls, transcript and composer even with live state", () => {
  const { AgentPreviewProvider } = load("components/agents/agent-preview.tsx", {
    react: { ...hooks, useState: (initial) => [initial === "idle" ? "live" : initial, () => {}] },
  });
  const agent = { id: "agent_fixture", name: "Fixture" };
  const active = AgentPreviewProvider({ agent, canStartPreview: true });
  assert.match(content(active), /End preview/);
  assert.ok(find(active, node => node.type === "form"));
  const denied = AgentPreviewProvider({ agent, canStartPreview: false });
  assert.doesNotMatch(content(denied), /End preview/);
  assert.equal(find(denied, node => node.type === "form"), undefined);
  assert.equal(find(denied, node => node.props["aria-label"] === "Transcript section"), undefined);
});


test("the saved-draft Preview explains the actual action boundary", () => {
  const { AgentPreviewProvider } = load("components/agents/agent-preview.tsx");
  const preview = AgentPreviewProvider({ agent: { id: "fixture" }, canStartPreview: true });
  assert.match(content(preview), /can use provider quota and save a transcript/);
  assert.match(content(preview), /External tools and workspace lifecycle webhooks are disabled/);
  assert.doesNotMatch(content(preview), /run real tools or webhooks/);
});
