// Opt-in Chromium regression, against a throwaway local OneOne stack only.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";

const origin = new URL(process.env.ONEONE_UAT_WORKFLOW_ORIGIN || "http://127.0.0.1:3000");
assert.ok(
  process.env.ONEONE_UAT_WORKFLOW_WRITE_FIXTURES === "1" &&
  origin.protocol === "http:" &&
  ["127.0.0.1", "[::1]"].includes(origin.hostname) &&
  origin.pathname === "/" && !origin.username && !origin.password && !origin.search && !origin.hash,
  "Set ONEONE_UAT_WORKFLOW_WRITE_FIXTURES=1 and use a disposable HTTP loopback stack.",
);
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM_BIN || undefined,
  headless: true,
  args: [
    "--disable-background-networking", "--disable-dev-shm-usage", "--disable-gpu", "--no-zygote",
  ],
});
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const node = (page, name) =>
  page.getByRole("region", { name: "Workflow canvas" }).getByText(name, { exact: true });
const field = (page, value) =>
  page.getByRole("textbox").and(page.locator(`input[value="${value}"]`));

async function assertFocus(locator) {
  await locator.evaluate(async (element) => {
    const end = Date.now() + 5000;
    while (document.activeElement !== element && Date.now() < end) {
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
    if (document.activeElement !== element) throw new Error("Expected control did not receive focus.");
  });
}

try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const blocked = [], errors = [];
  context.on("page", (page) => page.on("pageerror", (error) => errors.push(error.message)));
  await context.route("**/*", (route) => {
    if (new URL(route.request().url()).origin === origin.origin) return route.continue();
    blocked.push(route.request().resourceType());
    return route.abort();
  });
  async function api(method, path, payload, expected = 200) {
    const response = await context.request.fetch(new URL(`/api/v1${path}`, origin).href, {
      method,
      headers: { origin: origin.origin, "x-requested-with": "XMLHttpRequest" },
      ...(payload === undefined ? {} : { data: payload }),
    });
    assert.equal(response.status(), expected, `${method} ${path}`);
    return response.json();
  }
  const id = randomUUID();
  await api("POST", "/auth/register", {
    email: `workflow-qa-${id}@example.invalid`,
    password: `Synthetic-only-${id}!`,
    name: "Synthetic workflow QA",
    workspace_name: "Disposable workflow QA",
  }, 201);
  const agent = await api("POST", "/agents", { name: "Synthetic workflow conflict" }, 201);
  const path = `/agents/${encodeURIComponent(agent.id)}/workflow`;
  await api("PUT", path, {
    nodes: [
      { id: "start", kind: "trigger", title: "Initial trigger", x: 80, y: 60 },
      { id: "end", kind: "end", title: "Initial end", x: 350, y: 60 },
    ],
    edges: [{ id: "first", from: "start", to: "end" }],
  });
  const [winner, stale] = await Promise.all([context.newPage(), context.newPage()]);
  for (const page of [winner, stale]) {
    await page.goto(new URL(path, origin).href, { waitUntil: "networkidle" });
    await node(page, "Initial trigger").waitFor();
  }
  await field(winner, "Initial trigger").fill("Saved in the first tab");
  await node(stale, "Initial end").click();
  await field(stale, "Initial end").fill("Unsaved edit in the second tab");
  async function save(page, status) {
    const response = page.waitForResponse((item) =>
      item.request().method() === "PUT" && new URL(item.url()).pathname === `/api/v1${path}`
    );
    await button(page, "Save changes").click();
    assert.equal((await response).status(), status);
  }
  await save(winner, 200);
  await save(stale, 409);

  const trigger = button(stale, "Discard and load latest");
  const dialog = stale.getByRole("dialog", { name: "Discard unsaved workflow edits?" });
  const keep = button(dialog, "Keep editing");
  const confirm = button(dialog, "Discard and load");
  await trigger.focus();
  await stale.keyboard.press("Enter");
  await assertFocus(keep);
  await stale.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  await assertFocus(trigger);
  await stale.keyboard.press("Enter");
  await assertFocus(keep);
  await stale.keyboard.press("Enter");
  await dialog.waitFor({ state: "hidden" });
  await assertFocus(trigger);
  await field(stale, "Unsaved edit in the second tab").waitFor();

  let allowFailure;
  const failurePending = new Promise((resolve) => { allowFailure = resolve; });
  await stale.route(`**/api/v1${path}`, async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    await failurePending;
    return route.fulfill({ status: 503, json: { detail: "Synthetic recovery failure" } });
  });
  await stale.keyboard.press("Enter");
  await assertFocus(keep);
  await stale.keyboard.press("Tab");
  await assertFocus(confirm);
  await stale.keyboard.press("Enter");
  try {
    await assertFocus(button(dialog, "Loading…"));
    await stale.keyboard.press("Escape");
    assert.equal(await dialog.isVisible(), true);
  } finally {
    allowFailure();
  }
  const alert = dialog.getByRole("alert");
  await alert.waitFor();
  assert.match(await alert.textContent(), /Your edits are still here/);
  await assertFocus(confirm);
  // The modal hides the editor from the accessibility tree; inspect its value
  // without interacting with an element outside the current dialog.
  const unsaved = stale.locator('input[value="Unsaved edit in the second tab"]');
  assert.equal(await unsaved.inputValue(), "Unsaved edit in the second tab");

  await stale.unroute(`**/api/v1${path}`);
  await stale.keyboard.press("Enter");
  await dialog.waitFor({ state: "hidden" });
  await node(stale, "Saved in the first tab").waitFor();
  await node(stale, "Initial end").waitFor();
  await assertFocus(stale.getByRole("heading", { name: "Workflow", exact: true }).locator("span"));
  assert.equal(await trigger.count(), 0);
  assert.deepEqual(errors, []);
  assert.deepEqual(blocked, []);
  console.log("PASS: keyboard conflict recovery, preservation on 503, and focus after successful load.");
} finally {
  await browser.close();
}
