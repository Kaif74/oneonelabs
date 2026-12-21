import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../src/lib/auth-types.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const helpers = {};
new Function("exports", outputText)(helpers);
const { canEditWorkspaceContent, canManageWorkspaceCredentials } = helpers;

test("workspace content affordances allow interactive owners, admins, and editors", () => {
  for (const role of ["owner", "admin", "member"]) {
    assert.equal(canEditWorkspaceContent({ authMode: "session", role }), true);
    assert.equal(canEditWorkspaceContent({ authMode: "api_key", role }), false);
  }
  const editor = { authMode: "session", role: "member" };
  assert.equal(canManageWorkspaceCredentials(editor), false);
});

test("workspace content affordances are read-only for Viewer and unresolved roles", () => {
  for (const session of [
    undefined, null, {}, { role: "owner" },
    { authMode: "session" }, { authMode: "session", role: "viewer" },
    { authMode: "session", role: "unknown" },
  ]) assert.equal(canEditWorkspaceContent(session), false);
});
