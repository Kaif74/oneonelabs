import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

function harness(reply) {
  const source = readFileSync(new URL("../src/lib/oneone-data.ts", import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  const calls = [];
  new Function("require", "exports", "fetch", outputText)(
    () => ({ API_BASE: "/api/v1", ApiError: Error }),
    exports,
    async (url, init) => {
      calls.push({ url, ...init });
      return Response.json(reply);
    },
  );
  return { calls, client: exports };
}

test("Settings gets the literal purge phrase from the same server response as the workspace ID", async () => {
  const { client } = harness({
    workspace_id: "ws_fixture",
    workspace_name: "  Café Team  ",
    purge_confirmation_phrase: "PURGE Café Team",
  });
  const settings = await client.getDataRetention();
  assert.equal(settings.workspaceId, "ws_fixture");
  assert.equal(settings.purgeConfirmationPhrase, "PURGE Café Team");
});

test("an older backend does not make the browser invent a phrase", async () => {
  const { client } = harness({ workspace_id: "ws_fixture", workspace_name: "QA" });
  assert.equal((await client.getDataRetention()).purgeConfirmationPhrase, null);
});

test("purge sends the chosen data scope, exact text and intended workspace in one POST", async () => {
  const { calls, client } = harness({
    scope: "campaigns", deleted: {}, unlinked: {}, deleted_total: 0, purged_at: "2026-12-18",
  });
  const confirmation = "PURGE Café Team";
  await client.purgeWorkspaceData({ workspaceId: "ws_fixture", confirmation, scope: "campaigns" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/v1/data/purge");
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].credentials, "include");
  assert.deepEqual(JSON.parse(calls[0].body), {
    workspace_id: "ws_fixture", confirmation, scope: "campaigns",
  });
});

