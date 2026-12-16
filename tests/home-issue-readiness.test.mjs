import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import { isValidElement, Suspense } from "react";
import * as jsxRuntime from "react/jsx-runtime";
import ts from "typescript";

const source = readFileSync(new URL("../src/app/(workspace)/page.tsx", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;

const analytics = {
  days: 7, stats: [], byAgent: [],
  series: [{ date: "2026-12-16", label: "Dec 16", conversations: 0 }],
  summary: {
    conversations: 0, conversationsChange: 0, activeConversations: 0,
    avgDurationSec: 0, successRate: 0, csat: 0, calls: 0, connectRate: 0,
  },
};

function harness({ list, stats, overview = () => Promise.resolve(analytics) }) {
  const calls = [];
  const functions = {
    "react": { Suspense },
    "react/jsx-runtime": jsxRuntime,
    "next/link": { default: "Link" },
    "@/lib/oneone-api": {
      getWorkspaceAnalytics: () => { calls.push("analytics"); return overview(); },
      listAgents: async () => { calls.push("agents"); return []; },
      listRecentConversations: async (limit) => { calls.push("recent:" + limit); return []; },
      listIssues: () => { calls.push("list"); return list(); },
      getIssueStats: () => { calls.push("stats"); return stats(); },
    },
    "@/lib/oneone-api-server": {
      getServerAuthSession: async () => {
        calls.push("session");
        return { session: { user: { name: "Fixture Owner" }, workspace: { name: "Fixture workspace" } } };
      },
    },
    "@/lib/utils": { formatDuration: String },
  };
  const result = {};
  new Function("require", "exports", compiled)((id) =>
    functions[id] ?? new Proxy({}, { get: (_, name) => String(name) }), result);
  return { HomePage: result.default, calls };
}

function find(element, predicate) {
  if (Array.isArray(element)) {
    for (const child of element) {
      const match = find(child, predicate);
      if (match) return match;
    }
  } else if (isValidElement(element)) {
    if (predicate(element)) return element;
    return find(element.props.children, predicate);
  }
}

function textOf(element) {
  if (Array.isArray(element)) return element.map(textOf).join("");
  if (isValidElement(element)) return textOf(element.props.children);
  return typeof element === "string" || typeof element === "number" ? String(element) : "";
}

function render(element) {
  return element.type(element.props);
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

const sample = [{ title: "Example alert" }];
const active = { open: 2, investigating: 1 };
const empty = { open: 0, investigating: 0 };
const immediate = (value) => () => Promise.resolve(value);
const onNextTurn = Symbol("not ready on next turn");

for (const held of ["list", "stats"]) {
  test(`Home returns its genuine zero chart while ${held} is held; both issue requests started once`, async () => {
    const overview = deferred();
    const issue = deferred();
    const { HomePage, calls } = harness({
      list: held === "list" ? () => issue.promise : immediate(sample),
      stats: held === "stats" ? () => issue.promise : immediate(active),
      overview: () => overview.promise,
    });
    const pagePromise = HomePage();
    assert.deepEqual([...calls].sort(), ["agents", "analytics", "list", "recent:5", "session", "stats"]);
    overview.resolve(analytics);
    const page = await Promise.race([pagePromise, setImmediate(onNextTurn)]);
    assert.notEqual(page, onNextTurn, "Issue data blocked Home after analytics resolved");
    assert.match(textOf(page), /Number of conversations/);
    assert.deepEqual(find(page, (el) => el.type === "AreaChart").props.data, [0]);
    const issueBoundary = find(page, (el) => el.type === Suspense);
    const fallback = render(issueBoundary.props.fallback);
    assert.equal(fallback.props["aria-busy"], true);
    assert.match(textOf(fallback), /Loading issue status/);
    assert.doesNotMatch(textOf(fallback), /0 open|running cleanly/);
    assert.equal(find(fallback, (el) => el.props.href === "/issues").type, "Link");

    const waiting = render(issueBoundary.props.children);
    assert.equal(await Promise.race([waiting, setImmediate(onNextTurn)]), onNextTurn);
    issue.resolve(held === "list" ? sample : active);
    const resolved = render(await waiting);
    assert.match(textOf(resolved), /3 open.*Example alert/);
    assert.equal(resolved.props["aria-busy"], undefined);
    assert.equal(calls.filter((call) => call === "stats" || call === "list").length, 2);
  });
}

test("show a real zero only when stats know it; failed sources do not claim health or expose errors", async () => {
  const unavailable = () => Promise.reject(new Error("Private backend diagnostic"));
  const cases = [
    [immediate([]), immediate(empty), /0 open.*No open issues/, /Unavailable/],
    [immediate(sample), immediate(empty), /0 open.*Example alert/, /Unavailable/],
    [immediate(sample), unavailable, /Unavailable.*Example alert/, /0 open|running cleanly/],
    [unavailable, immediate(empty), /0 open.*Issue details unavailable/, /running cleanly/],
    [unavailable, immediate(active), /3 open.*Issue details unavailable/, /running cleanly/],
    [immediate([]), immediate(active), /3 open.*Issue details unavailable/, /running cleanly/],
    [unavailable, unavailable, /Unavailable.*Issue details unavailable/, /0 open|running cleanly/],
    [immediate([]), immediate({ open: null, investigating: null }), /Unavailable/, /0 open|running cleanly/],
    [immediate([]), immediate({}), /Unavailable/, /NaN open|running cleanly/],
    [immediate([]), immediate({ open: -1, investigating: 1 }), /Unavailable/, /0 open|running cleanly/],
    [immediate([]), immediate({ open: 0.5, investigating: 0 }), /Unavailable/, /0.5 open|running cleanly/],
    [immediate([]), immediate({ open: "0", investigating: "0" }), /Unavailable/, /00? open|running cleanly/],
    [immediate([]), immediate({ open: Number.MAX_SAFE_INTEGER, investigating: 1 }), /Unavailable/, /9007199254740992 open|running cleanly/],
  ];
  for (const [list, stats, wanted, notWanted] of cases) {
    const { HomePage } = harness({ list, stats });
    const page = await HomePage();
    const issueBoundary = find(page, (el) => el.type === Suspense);
    const card = render(await render(issueBoundary.props.children));
    assert.match(textOf(card), wanted);
    assert.doesNotMatch(textOf(card), notWanted);
    assert.doesNotMatch(textOf(card), /Private backend diagnostic/);
    assert.match(textOf(page), /Number of conversations/);
  }
});

test("a long issue and its loading placeholder keep the same bounded visual slot and full title", async () => {
  const fullTitle = "X".repeat(200);
  const { HomePage } = harness({ list: immediate([{ title: fullTitle }]), stats: immediate(active) });
  const page = await HomePage();
  const issueBoundary = find(page, (el) => el.type === Suspense);
  const fallback = render(issueBoundary.props.fallback);
  const card = render(await render(issueBoundary.props.children));
  const loadingTitle = find(fallback, (el) => el.type === "p");
  const issueTitle = find(card, (el) => el.type === "p");
  assert.equal(issueTitle.props.className, loadingTitle.props.className);
  for (const className of ["line-clamp-2", "h-[3.25em]", "[overflow-wrap:anywhere]"]) {
    assert.ok(issueTitle.props.className.split(" ").includes(className));
  }
  assert.equal(issueTitle.props.title, fullTitle);
  assert.equal(textOf(issueTitle), fullTitle);
  assert.equal(find(card, (el) => el.props.href === "/issues").type, "Link");
});
