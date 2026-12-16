import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/components/workflow/workflow-canvas-bounds.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText)(exports);

const { getRenderableWorkflowNodes, getWorkflowCanvasBounds, WORKFLOW_NODE_WIDTH, WORKFLOW_NODE_HEIGHT } = exports;
const fixture = (count) => Array.from({ length: count }, (_, i) => ({
  x: 36 + (i % 6) * 235, y: 40 + Math.floor(i / 6) * 112,
}));

test("empty and small graphs keep the original viewport workspace", () => {
  const minimum = { minX: 0, minY: 0, width: 1480, height: 660 };
  assert.deepEqual(getWorkflowCanvasBounds([]), minimum);
  assert.deepEqual(getWorkflowCanvasBounds(fixture(24)), minimum);
});

test("the connector paint area grows with 96- and 240-node graphs", () => {
  assert.deepEqual(getWorkflowCanvasBounds(fixture(96)), {
    minX: 0, minY: 0, width: 1480, height: 1858,
  });
  assert.deepEqual(getWorkflowCanvasBounds(fixture(240)), {
    minX: 0, minY: 0, width: 1480, height: 4546,
  });
});

test("a shifted origin keeps negative and fractional imported coordinates aligned", () => {
  const nodes = [{ x: -275.5, y: -121.25 }, { x: 1498.8, y: 800.1 }];
  const { minX, minY, width, height } = getWorkflowCanvasBounds(nodes);
  assert.deepEqual({ minX, minY, width, height }, {
    minX: -300, minY: -146, width: 2023, height: 1085,
  });
  for (const { x, y } of nodes) {
    assert.ok(x - minX >= 24);
    assert.ok(y - minY >= 24);
    assert.ok(width - (x - minX + WORKFLOW_NODE_WIDTH) >= 24);
    assert.ok(height - (y - minY + WORKFLOW_NODE_HEIGHT) >= 24);
  }
});

test("inspector-only text changes do not change the paint bounds", () => {
  const n = { x: 36, y: 1072, config: { instructions: "Before" } };
  const next = { ...n, config: { instructions: "After" } };
  assert.deepEqual(getWorkflowCanvasBounds([n]), getWorkflowCanvasBounds([next]));
});

test("extreme imported coordinates use nearby paint positions without mutating the draft", () => {
  const healthy = { id: "ok", x: 160, y: 220, config: {} };
  const extreme = { id: "away", x: -50_000_000, y: 50_000_000, config: { instructions: "keep" } };
  const another = { id: "high", x: 1e12, y: 0, config: {} };
  const ordinary = [healthy];
  assert.equal(getRenderableWorkflowNodes(ordinary), ordinary);
  const shown = getRenderableWorkflowNodes([healthy, extreme, another]);
  assert.equal(shown[0], healthy);
  assert.deepEqual(shown[1], { ...extreme, x: 36, y: 342 });
  assert.equal(shown[1].config, extreme.config);
  assert.deepEqual(shown[2], { ...another, x: 260, y: 342 });
  assert.deepEqual(getWorkflowCanvasBounds(shown), { minX: 0, minY: 0, width: 1480, height: 660 });
  assert.equal(extreme.x, -50_000_000);
  assert.equal(extreme.y, 50_000_000);
});
