import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const exports = {};
new Function("exports", ts.transpileModule(
  readFileSync(new URL("../src/components/workflow/workflow-canvas-bounds.ts", import.meta.url), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } },
).outputText)(exports);

const {
  getAvailableWorkflowNodePosition,
  getRenderableWorkflowNodes,
  getWorkflowCanvasBounds,
  getWorkflowCanvasLayout,
  getWorkflowFitZoom,
  getWorkflowGraphBounds,
  getWorkflowScrollForCenter,
  getWorkflowViewCenter,
  getWorkflowZoomStep,
  WORKFLOW_NODE_WIDTH,
  WORKFLOW_NODE_HEIGHT,
} = exports;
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


test("fit ignores the minimum workspace, avoiding an unnecessary zoom-out for a small graph", () => {
  const viewport = { width: 360, height: 660 };
  const nodes = [{ x: 1200, y: 880 }];
  const graph = getWorkflowGraphBounds(nodes);
  assert.deepEqual(graph, { minX: 1176, minY: 856, width: 248, height: 162 });
  assert.ok(getWorkflowFitZoom(getWorkflowCanvasBounds(nodes), viewport) < 1);
  assert.equal(getWorkflowFitZoom(graph, viewport), 1);
  const layout = getWorkflowCanvasLayout(graph, viewport, 1);
  assert.equal(layout.offsetX, 56);
  assert.equal(layout.offsetY, 249);
  assert.equal(layout.width, viewport.width);
  assert.equal(layout.height, viewport.height);
});

test("mobile fit includes every card across large or negative coordinates", () => {
  const ordinary = fixture(240);
  const nodes = [...ordinary, { x: -2400, y: -1375 }, { x: 5000, y: 8200 }];
  const bounds = getWorkflowGraphBounds(nodes);
  for (const viewport of [{ width: 343, height: 660 }, { width: 970, height: 660 }]) {
    const zoom = getWorkflowFitZoom(bounds, viewport);
    const layout = getWorkflowCanvasLayout(bounds, viewport, zoom);
    assert.equal(layout.width, viewport.width);
    assert.equal(layout.height, viewport.height);
    for (const { x, y } of nodes) {
      const left = (x - bounds.minX) * zoom + layout.offsetX;
      const top = (y - bounds.minY) * zoom + layout.offsetY;
      assert.ok(left >= 16 && top >= 16);
      assert.ok(left + WORKFLOW_NODE_WIDTH * zoom <= viewport.width - 16);
      assert.ok(top + WORKFLOW_NODE_HEIGHT * zoom <= viewport.height - 16);
    }
  }
});

test("extreme sparse graphs can fit below the manual limit and zoom back in", () => {
  const nodes = [{ x: -90_000, y: -90_000 }, { x: 90_000, y: 90_000 }];
  const fit = getWorkflowFitZoom(getWorkflowGraphBounds(nodes), { width: 320, height: 660 });
  assert.ok(fit > 0 && fit < 0.01);
  assert.equal(getWorkflowZoomStep(fit, -1, fit), fit);
  assert.equal(getWorkflowZoomStep(fit, 1, fit), fit * 1.25);
  assert.equal(getWorkflowZoomStep(0.25, -1, 0.5), 0.25);
  assert.equal(getWorkflowZoomStep(1.9, 1, 0.5), 2);
});

test("zoom keeps the visible world center across a shifted origin", () => {
  const nodes = [{ x: -900, y: -120 }, { x: 2000, y: 1800 }];
  const viewport = { width: 800, height: 660 };
  const workspace = getWorkflowCanvasBounds(nodes);
  const start = getWorkflowCanvasLayout(workspace, viewport, 1);
  const center = getWorkflowViewCenter(start, viewport, { x: 1000, y: 550 });
  const next = getWorkflowCanvasLayout(workspace, viewport, 1.25);
  const scroll = getWorkflowScrollForCenter(center, next, viewport);
  assert.deepEqual(getWorkflowViewCenter(next, viewport, scroll), center);
  assert.deepEqual(getWorkflowScrollForCenter({ x: -9999, y: -9999 }, next, viewport), { x: 0, y: 0 });
});

test("empty or not measured fit returns the default workspace and zoom", () => {
  assert.deepEqual(getWorkflowGraphBounds([]), getWorkflowCanvasBounds([]));
  assert.equal(getWorkflowFitZoom(getWorkflowGraphBounds([]), { width: 0, height: 0 }), 1);
});


function assertSeparate(spot, nodes) {
  assert.ok(spot);
  for (const node of nodes) {
    assert.ok(
      Math.abs(spot.x - node.x) >= WORKFLOW_NODE_WIDTH ||
      Math.abs(spot.y - node.y) >= WORKFLOW_NODE_HEIGHT,
      `${JSON.stringify(spot)} overlaps ${JSON.stringify(node)}`,
    );
  }
}

test("repeated Add positions cards in stable rows with a gap", () => {
  const nodes = [];
  for (let i = 0; i < 7; i++) {
    const spot = getAvailableWorkflowNodePosition(nodes);
    assertSeparate(spot, nodes);
    nodes.push(spot);
  }
  assert.deepEqual(nodes, [
    { x: 80, y: 60 }, { x: 320, y: 60 }, { x: 560, y: 60 },
    { x: 800, y: 60 }, { x: 1040, y: 60 }, { x: 80, y: 170 }, { x: 320, y: 170 },
  ]);
});

test("Add avoids irregular and overlapping imports without changing them", () => {
  const nodes = Object.freeze([
    Object.freeze({ x: -90.5, y: 50.25 }),
    Object.freeze({ x: 97, y: 132 }),
    Object.freeze({ x: 157, y: 60 }),
  ]);
  const spot = getAvailableWorkflowNodePosition(nodes);
  assert.deepEqual(spot, { x: 560, y: 60 });
  assertSeparate(spot, nodes);
});

test("Duplicate tries nearby clear positions and wraps the last grid column", () => {
  const source = { x: 320, y: 60 };
  assert.deepEqual(getAvailableWorkflowNodePosition([source], source), { x: 560, y: 60 });
  const occupiedRight = { x: 530, y: 45 };
  const below = getAvailableWorkflowNodePosition([source, occupiedRight], source);
  assert.deepEqual(below, { x: 320, y: 170 });
  assertSeparate(below, [source, occupiedRight]);
  const rowEnd = { x: 1040, y: 60 };
  assert.deepEqual(getAvailableWorkflowNodePosition([rowEnd], rowEnd), { x: 1040, y: 170 });
});

test("Duplicate falls back to a clear grid slot when its neighboring positions are occupied", () => {
  const source = { x: 560, y: 170 };
  const nodes = [source, { x: 320, y: 170 }, { x: 800, y: 170 }, { x: 560, y: 60 }, { x: 560, y: 280 }];
  const spot = getAvailableWorkflowNodePosition(nodes, source);
  assert.deepEqual(spot, { x: 80, y: 60 });
  assertSeparate(spot, nodes);
});

test("placement respects normalized legacy display positions and the display coordinate limits", () => {
  const extreme = { id: "legacy", x: 1e12, y: -1e12 };
  const rendered = getRenderableWorkflowNodes([extreme]);
  const legacyCopy = getAvailableWorkflowNodePosition(rendered, rendered[0]);
  assertSeparate(legacyCopy, getRenderableWorkflowNodes([extreme, legacyCopy]).slice(0, 1));
  assert.deepEqual(extreme, { id: "legacy", x: 1e12, y: -1e12 });
  const boundary = { x: -100_000, y: 100_000 };
  const copy = getAvailableWorkflowNodePosition([boundary], boundary);
  assert.deepEqual(copy, { x: -99_760, y: 100_000 });
  assertSeparate(copy, [boundary]);
});
