import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setImmediate } from "node:timers/promises";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import ts from "typescript";

// Exercise the real rendered controls and click handlers without a browser,
// provider credentials, or network calls.
const source = readFileSync(
  new URL("../src/components/telephony/call-recording-panel.tsx", import.meta.url),
  "utf8",
);
const compiled = ts.transpileModule(source, {
  fileName: "call-recording-panel.tsx",
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;

const stamp = "2026-12-16T15:00:00Z";
const basePolicy = {
  enabled: true,
  status: "awaiting_disclosure",
  mode: "explicit",
  blockedReason: "",
  disclosureRequired: true,
  disclosureText: "This call may be recorded.",
  disclosurePlayedAt: null,
  consentRequired: true,
  consentGrantedAt: null,
  consentWithdrawnAt: null,
  captureStartedAt: null,
};
const ready = {
  status: "ready",
  disclosurePlayedAt: stamp,
  consentGrantedAt: stamp,
};
const started = { ...ready, status: "started", captureStartedAt: stamp };
const withdrawn = { ...started, status: "withdrawn", consentWithdrawnAt: stamp };
const media = {
  status: "available",
  sizeBytes: 100,
  channels: "mono",
  durationSec: 1,
  canPlay: true,
  canDownload: true,
  canExport: true,
};

function renderPanel({ policy, recording = null, status = "in_progress", confirmed = true, withdrawalState }) {
  const call = { id: "call_demo", status, direction: "outbound" };
  const hooks = [{ policy: { ...basePolicy, ...policy }, recording, consentEvents: [] }, false, false];
  const requests = [];
  const notices = [];
  let hook = 0;
  const makeElement = (type, props) => ({ type, props });
  const modules = {
    react: {
      useState(initial) {
        const i = hook++;
        const value = hooks[i] ?? initial;
        return [value, (next) => { hooks[i] = next; }];
      },
      useCallback: (fn) => fn,
      useEffect() {},
    },
    "react/jsx-runtime": { jsx: makeElement, jsxs: makeElement, Fragment: "Fragment" },
    "lucide-react": {},
    sonner: { toast: { success: (message) => notices.push(message), error() {} } },
    "@/components/ui/badge": { Badge: "Badge" },
    "@/components/ui/button": { Button: "Button" },
    "@/components/ui/dialog": Object.fromEntries(
      ["Dialog", "DialogBody", "DialogContent", "DialogDescription", "DialogFooter",
        "DialogHeader", "DialogTitle"].map((name) => [name, name]),
    ),
    "@/lib/oneone-api": {
      async recordCallConsent(callId, input) {
        requests.push([callId, input.action]);
        return withdrawalState ?? { ...hooks[0], policy: { ...basePolicy, ...withdrawn } };
      },
      callRecordingMediaUrl: () => "/mock/media",
      callRecordingDownloadUrl: () => "/mock/download",
      callRecordingExportUrl: () => "/mock/export",
    },
  };
  const exports = {};
  runInNewContext(compiled, {
    exports,
    require: (name) => {
      assert.ok(Object.hasOwn(modules, name), name);
      return modules[name];
    },
    window: { confirm: () => confirmed },
  });
  function render() {
    hook = 0;
    return exports.CallRecordingPanel({ call, open: true, onOpenChange() {} });
  }
  return { render, requests, notices };
}

function elements(node, type) {
  if (Array.isArray(node)) return node.flatMap((child) => elements(child, type));
  if (!node || typeof node !== "object") return [];
  return [...(node.type === type ? [node] : []), ...elements(node.props?.children, type)];
}

function textContent(node) {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(textContent).join("");
  return textContent(node?.props?.children ?? []);
}

const actionNames = new Set([
  "Mark disclosure played", "Grant consent", "Decline", "Withdraw consent",
  "Stop and delete recording", "Start capture", "Retry capture",
]);
for (const [name, policy, status, expected] of [
  ["awaiting disclosure", {}, "in_progress", ["Mark disclosure played"]],
  ["awaiting consent", { status: "awaiting_consent", disclosurePlayedAt: stamp },
    "in_progress", ["Grant consent", "Decline"]],
  ["granted before capture", ready, "in_progress", ["Withdraw consent", "Start capture"]],
  ["capturing", started, "in_progress", ["Withdraw consent"]],
  ["capturing without explicit consent", { ...started, mode: "disclosure",
    consentRequired: false, consentGrantedAt: null }, "in_progress", ["Stop and delete recording"]],
  ["capture failed", { ...ready, status: "failed" }, "in_progress",
    ["Withdraw consent", "Retry capture"]],
  ["completed call with consent", ready, "completed", ["Withdraw consent"]],
  ["withdrawn", withdrawn, "in_progress", []],
  ["blocked", { status: "blocked" }, "in_progress", []],
  ["disabled", { enabled: false, status: "disabled" }, "in_progress", []],
]) {
  test(name, () => {
    const { render } = renderPanel({ policy, status });
    const actions = elements(render(), "Button").map(textContent).filter((v) => actionNames.has(v));
    assert.deepEqual(actions, expected);
  });
}

test("confirmed withdrawal sends the existing action and removes media controls", async () => {
  const { render, requests } = renderPanel({ policy: started, recording: media });
  assert.equal(elements(render(), "audio").length, 1);
  elements(render(), "Button").find((node) => textContent(node) === "Withdraw consent")
    .props.onClick();
  await setImmediate();

  assert.deepEqual(requests, [["call_demo", "withdraw"]]);
  const after = render();
  assert.equal(elements(after, "audio").length, 0);
  assert.equal(elements(after, "a").length, 0);
  assert.ok(!elements(after, "Button").some((node) => actionNames.has(textContent(node))));
});

test("cancelled withdrawal does not send any request", async () => {
  const { render, requests } = renderPanel({ policy: started, confirmed: false });
  elements(render(), "Button").find((node) => textContent(node) === "Withdraw consent")
    .props.onClick();
  await setImmediate();
  assert.deepEqual(requests, []);
});

test("queued capture without a grant or start timestamp can be withdrawn, not started again", async () => {
  const noGrant = { ...basePolicy, mode: "none", status: "ready",
    disclosureRequired: false, consentRequired: false };
  const requested = { status: "requested", failureReason: "start_pending", channels: "dual" };
  const { render, requests, notices } = renderPanel({
    policy: noGrant,
    recording: requested,
    withdrawalState: {
      policy: { ...noGrant, status: "withdrawn", consentWithdrawnAt: stamp },
      recording: { ...requested, status: "deletion_pending", deletionStatus: "pending",
        failureReason: "" },
      consentEvents: [],
    },
  });

  const panel = render();
  assert.match(textContent(panel), /Capture queued/);
  assert.doesNotMatch(textContent(panel), /start pending/i);
  const buttons = elements(panel, "Button");
  assert.ok(!buttons.some((node) => textContent(node) === "Start capture"));
  buttons.find((node) => textContent(node) === "Stop and delete recording").props.onClick();
  await setImmediate();

  assert.deepEqual(requests, [["call_demo", "withdraw"]]);
  assert.deepEqual(notices, ["Recording stop and deletion requested"]);
  assert.match(textContent(render()), /deletion pending/i);
  assert.ok(!elements(render(), "Button").some((node) => actionNames.has(textContent(node))));
});

test("media processing suppresses Start while retaining the stop and deletion action", () => {
  const { render } = renderPanel({
    policy: { status: "ready", mode: "disclosure", consentRequired: false, disclosurePlayedAt: stamp },
    recording: { status: "processing", channels: "dual" },
  });
  const actions = elements(render(), "Button").map(textContent).filter((v) => actionNames.has(v));
  assert.deepEqual(actions, ["Stop and delete recording"]);
});
