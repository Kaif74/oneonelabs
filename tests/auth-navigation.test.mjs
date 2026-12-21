import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/auth-navigation.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
});
const { authContinuation, protectedReturnTo, SESSION_UNAVAILABLE_PATH } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("guard destinations retain the exact protected path and query", () => {
  for (const target of [
    "/settings?section=providers", "/agents/fixture-agent/agent?panel=voice",
    "/conversations?channel=Phone&previews=1", "/setup",
  ]) {
    for (const route of ["/login", SESSION_UNAVAILABLE_PATH]) {
      const local = new URL(authContinuation(route, target), "https://oneone.invalid");
      assert.equal(local.pathname, route);
      assert.equal(local.searchParams.get("returnTo"), target);
    }
  }
});

test("external and recursive auth destinations are never accepted", () => {
  for (const target of [
    "https://example.invalid/path", "//example.invalid", "/\\example.invalid",
    "/%2f%2fexample.invalid", "/agents/%2e%2e/login", "/agents/../login",
    "/login", "/session-unavailable", "/api/v1/auth/logout", "/settings#retry",
    ["https://example.invalid", "/agents"], "/agents?search=" + "x".repeat(3000),
  ]) {
    assert.equal(protectedReturnTo(target), null, String(target));
    assert.equal(authContinuation("/login", target), "/login");
    assert.equal(authContinuation(SESSION_UNAVAILABLE_PATH, target), SESSION_UNAVAILABLE_PATH);
  }
  assert.equal(protectedReturnTo("/"), "/");
});
