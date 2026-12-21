import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const providerPath = "components/settings/provider-settings.tsx";
const settingsPath = "components/settings/settings-view.tsx";
const groq = "https://api.groq.com/openai/v1";
const jsx = (type, props, key) => ({ type, props, key });
const router = { refresh: () => {} };
const react = {
  useState: (value) => [typeof value === "function" ? value() : value, () => {}],
  useRef: (current) => ({ current }),
  useCallback: (callback) => callback,
  useId: () => "fixture-id",
  useEffect: () => {},
};

function load(path, dependencies = {}) {
  const source = readFileSync(new URL("../src/" + path, import.meta.url), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const stubs = {
    react,
    "react/jsx-runtime": { jsx, jsxs: jsx },
    "next/navigation": { useRouter: () => router },
    "@/lib/utils": { cn: (...parts) => parts.join(" ") },
    "@/lib/provider-client": { GROQ_ENDPOINT: groq, DEEPGRAM_ENDPOINT: "https://api.deepgram.com", isVerifiablePreset: () => false },
    ...dependencies,
  };
  const exports = {};
  new Function("require", "exports", compiled)(
    (specifier) => stubs[specifier] ?? new Proxy({}, { get: (_, name) => String(name) }),
    exports,
  );
  return exports;
}

function flatten(node) {
  if (Array.isArray(node)) return node.flatMap(flatten);
  if (!node || typeof node !== "object") return [];
  return [node, ...flatten(node.props?.children)];
}

function text(node) {
  if (Array.isArray(node)) return node.map(text).join("");
  if (node?.props) return text(node.props.children);
  return typeof node === "string" ? node : "";
}

test("read-only credential settings show guidance instead of mounting the API-key manager", () => {
  const { SettingsView } = load(settingsPath);
  const manager = (tree) => flatten(tree).some((node) => node.type?.name === "ApiKeysSettings");
  const tree = SettingsView({ initialSection: "api-keys", canManageCredentials: false });
  assert.equal(manager(tree), false);
  assert.match(text(tree), /Only workspace owners and admins can manage API keys/);
  assert.equal(manager(SettingsView({ initialSection: "api-keys", canManageCredentials: true })), true);
});

test("provider role updates remount only the provider settings, resetting its private form state", () => {
  const { SettingsView } = load(settingsPath);
  const provider = (allowed) => flatten(SettingsView({ initialSection: "providers", canManageCredentials: allowed }))
    .find((node) => node.type === "ProviderSettings");
  assert.notEqual(provider(true)?.key, provider(false)?.key);
  assert.equal(provider(false)?.props.canManageCredentials, false);
});

test("provider viewers retain masked inspection but no admin-only connection actions", () => {
  const { ProviderSettings } = load(providerPath);
  const fixture = {
    data: {
      connections: [{
        id: "fictional", name: "Fictional LLM", endpoint: groq, kind: "llm", model: "fixture-model",
        has_credentials: true, status: "untested",
      }],
      agents: [{ id: "agent", name: "Fictional agent" }],
    },
  };
  const guarded = ["Rotate key", "Check access", "Change models", "Save agent providers"];
  for (const allowed of [false, true]) {
    const tree = ProviderSettings({ ...fixture, canManageCredentials: allowed });
    const buttons = flatten(tree).filter((node) => node.type === "Button").map(text);
    assert.match(text(tree), /Fictional LLM.*Configured.*Fictional agent/);
    for (const action of guarded) assert.equal(buttons.includes(action), allowed, action);
  }
});
