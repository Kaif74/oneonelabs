import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const chartId = "conversation-analytics";

test("Conversations Analytics links directly to the workspace conversation chart", () => {
  const conversations = readFileSync(
    new URL("../src/components/conversations/conversations-view.tsx", import.meta.url),
    "utf8",
  );
  const home = readFileSync(new URL("../src/app/(workspace)/page.tsx", import.meta.url), "utf8");
  const href = conversations.match(
    /<Link href="([^"]+)">\s*<BarChart3\b[^>]*\/>\s*Analytics\s*<\/Link>/,
  )?.[1];

  assert.equal(href, `/#${chartId}`);
  assert.match(
    home,
    /<AnchoredCardTitle id="conversation-analytics">\s*Number of conversations\s*<\/AnchoredCardTitle>/,
  );
});

test("a late-mounting chart handles only its own fragment and adds no tab stop", async () => {
  const source = readFileSync(
    new URL("../src/components/common/anchored-card-title.tsx", import.meta.url),
    "utf8",
  );
  const compiled = ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS },
  }).outputText;

  for (const hash of ["", "#some-other-section", `#${chartId}`]) {
    const calls = [];
    const effects = [];
    const stubs = {
      react: { useEffect: (effect) => effects.push(effect), useRef: (current) => ({ current }) },
      "react/jsx-runtime": { jsx: (type, props) => ({ type, props }) },
      "@/components/ui/card": { CardTitle: "CardTitle" },
    };
    const frames = [];
    let fontsReady;
    const window = { location: { hash }, requestAnimationFrame: (callback) => frames.push(callback) };
    const document = { fonts: { ready: new Promise((resolve) => { fontsReady = resolve; }) } };
    const exports = {};
    new Function("require", "exports", "window", "document", compiled)(
      (id) => stubs[id], exports, window, document,
    );

    const { props } = exports.AnchoredCardTitle({ id: chartId, children: "Number of conversations" });
    props.ref.current = {
      scrollIntoView: (options) => calls.push(["scroll", options]),
      focus: (options) => calls.push(["focus", options]),
    };
    assert.equal(props.id, chartId);
    assert.equal(props.tabIndex, -1);
    assert.deepEqual(calls, []);
    effects.forEach((effect) => effect());
    assert.equal(frames.length, 0, "Wait for the heading's fonts before scrolling");
    fontsReady();
    await document.fonts.ready;
    frames.forEach((frame) => frame());
    assert.deepEqual(calls, hash === `#${chartId}` ? [
      ["scroll", { block: "start", behavior: "instant" }],
      ["focus", { preventScroll: true }],
    ] : []);
  }
});
