export const WORKFLOW_NODE_WIDTH = 200;
export const WORKFLOW_NODE_HEIGHT = 74;

const MIN_CANVAS_WIDTH = 1480;
const MIN_CANVAS_HEIGHT = 660;
const CONTENT_PADDING = 24;
// Space for the stage legend (including its bottom margin), below every card.
const LEGEND_CLEARANCE = 64;
// The workflow API accepts arbitrary floats. Keep unreadably distant imported
// coordinates out of the browser's CSS/SVG limits without changing the draft.
const MAX_DISPLAY_COORDINATE = 100_000;

type CanvasPosition = Readonly<{ x: number; y: number }>;

export function getRenderableWorkflowNodes<T extends CanvasPosition>(nodes: readonly T[]) {
  const canPlace = ({ x, y }: CanvasPosition) =>
    Number.isFinite(x) && Number.isFinite(y) &&
    Math.abs(x) <= MAX_DISPLAY_COORDINATE && Math.abs(y) <= MAX_DISPLAY_COORDINATE;

  let maxBottom = 0;
  let needsFallback = false;
  for (const node of nodes) {
    if (canPlace(node)) maxBottom = Math.max(maxBottom, node.y + WORKFLOW_NODE_HEIGHT);
    else needsFallback = true;
  }
  if (!needsFallback) return nodes;

  let index = 0;
  return nodes.map((node) => {
    if (canPlace(node)) return node;
    const slot = index++;
    return {
      ...node,
      x: 36 + (slot % 6) * (WORKFLOW_NODE_WIDTH + CONTENT_PADDING),
      y: Math.max(40, maxBottom + CONTENT_PADDING * 2) +
        Math.floor(slot / 6) * (WORKFLOW_NODE_HEIGHT + CONTENT_PADDING * 2),
    };
  });
}

const NEW_NODE_ORIGIN = { x: 80, y: 60 };
const NEW_NODE_COLUMNS = 5;
const NEW_NODE_STEP_X = WORKFLOW_NODE_WIDTH + 40;
const NEW_NODE_STEP_Y = WORKFLOW_NODE_HEIGHT + 36;

// Work in canvas coordinates, not scaled viewport pixels. Only the incoming
// card gets a new position; even overlapping or imported cards stay as drawn.
export function getAvailableWorkflowNodePosition(
  renderedNodes: readonly CanvasPosition[],
  near?: CanvasPosition,
): CanvasPosition | null {
  const available = (x: number, y: number) =>
    Math.abs(x) <= MAX_DISPLAY_COORDINATE && Math.abs(y) <= MAX_DISPLAY_COORDINATE &&
    renderedNodes.every((node) =>
      Math.abs(node.x - x) >= NEW_NODE_STEP_X || Math.abs(node.y - y) >= NEW_NODE_STEP_Y
    );

  if (near) {
    const { x, y } = near;
    const neighbors = [
      { x: x + NEW_NODE_STEP_X, y },
      { x, y: y + NEW_NODE_STEP_Y },
      { x: x - NEW_NODE_STEP_X, y },
      { x, y: y - NEW_NODE_STEP_Y },
    ];
    // Wrap duplicates below instead of indefinitely widening an ordinary row.
    if (neighbors[0].x > NEW_NODE_ORIGIN.x + (NEW_NODE_COLUMNS - 1) * NEW_NODE_STEP_X) {
      [neighbors[0], neighbors[1]] = [neighbors[1], neighbors[0]];
    }
    const spot = neighbors.find((neighbor) => available(neighbor.x, neighbor.y));
    if (spot) return spot;
  }

  for (let y = NEW_NODE_ORIGIN.y; y <= MAX_DISPLAY_COORDINATE; y += NEW_NODE_STEP_Y) {
    for (let column = 0; column < NEW_NODE_COLUMNS; column++) {
      const x = NEW_NODE_ORIGIN.x + column * NEW_NODE_STEP_X;
      if (available(x, y)) return { x, y };
    }
  }

  return null;
}

export function getWorkflowCanvasBounds(nodes: readonly CanvasPosition[]) {
  let minX = 0;
  let minY = 0;
  let maxX = MIN_CANVAS_WIDTH;
  let maxY = MIN_CANVAS_HEIGHT;

  // Connector endpoints and their curve controls stay within the node bounds.
  // Leave room for the ports, labels and marker strokes around that geometry.
  for (const { x, y } of nodes) {
    if (Number.isFinite(x)) {
      minX = Math.min(minX, Math.floor(x - CONTENT_PADDING));
      maxX = Math.max(maxX, Math.ceil(x + WORKFLOW_NODE_WIDTH + CONTENT_PADDING));
    }
    if (Number.isFinite(y)) {
      minY = Math.min(minY, Math.floor(y - CONTENT_PADDING));
      maxY = Math.max(maxY, Math.ceil(y + WORKFLOW_NODE_HEIGHT + LEGEND_CLEARANCE));
    }
  }

  return { minX, minY, width: maxX - minX, height: maxY - minY };
}


export const WORKFLOW_DEFAULT_ZOOM = 1;
export const WORKFLOW_MAX_ZOOM = 2;
const MANUAL_MIN_ZOOM = 0.25;
const ZOOM_STEP = 1.25;
const FIT_VIEW_PADDING = 16;

type ViewportSize = Readonly<{ width: number; height: number }>;
type CanvasBounds = ReturnType<typeof getWorkflowCanvasBounds>;

// Fit the graph, not the minimum-size workspace around it. Use the same
// render positions as the drawing so imported nodes and their edges agree.
export function getWorkflowGraphBounds(nodes: readonly CanvasPosition[]): CanvasBounds {
  if (!nodes.length) return getWorkflowCanvasBounds(nodes);

  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const { x, y } of nodes) {
    minX = Math.min(minX, Math.floor(x - CONTENT_PADDING));
    minY = Math.min(minY, Math.floor(y - CONTENT_PADDING));
    maxX = Math.max(maxX, Math.ceil(x + WORKFLOW_NODE_WIDTH + CONTENT_PADDING));
    maxY = Math.max(maxY, Math.ceil(y + WORKFLOW_NODE_HEIGHT + LEGEND_CLEARANCE));
  }

  return { minX, minY, width: maxX - minX, height: maxY - minY };
}

export function getWorkflowFitZoom(bounds: CanvasBounds, viewport: ViewportSize) {
  const shortest = Math.min(viewport.width, viewport.height);
  if (shortest <= 0) return WORKFLOW_DEFAULT_ZOOM;
  const padding = Math.min(FIT_VIEW_PADDING, shortest / 4);
  return Math.min(
    WORKFLOW_DEFAULT_ZOOM,
    (viewport.width - 2 * padding) / bounds.width,
    (viewport.height - 2 * padding) / bounds.height,
  );
}

export function getWorkflowZoomStep(zoom: number, direction: -1 | 1, fitZoom: number) {
  const minZoom = Math.min(MANUAL_MIN_ZOOM, fitZoom);
  return Math.max(minZoom, Math.min(WORKFLOW_MAX_ZOOM, zoom * (direction > 0 ? ZOOM_STEP : 1 / ZOOM_STEP)));
}

export function getWorkflowCanvasLayout(bounds: CanvasBounds, viewport: ViewportSize, zoom: number) {
  const width = bounds.width * zoom;
  const height = bounds.height * zoom;
  return {
    width: Math.max(viewport.width, width),
    height: Math.max(viewport.height, height),
    offsetX: Math.max(0, (viewport.width - width) / 2),
    offsetY: Math.max(0, (viewport.height - height) / 2),
    minX: bounds.minX,
    minY: bounds.minY,
    zoom,
  };
}

type CanvasLayout = ReturnType<typeof getWorkflowCanvasLayout>;

export function getWorkflowViewCenter(
  layout: CanvasLayout,
  viewport: ViewportSize,
  scroll: CanvasPosition,
): CanvasPosition {
  return {
    x: layout.minX + (scroll.x + viewport.width / 2 - layout.offsetX) / layout.zoom,
    y: layout.minY + (scroll.y + viewport.height / 2 - layout.offsetY) / layout.zoom,
  };
}

export function getWorkflowScrollForCenter(
  center: CanvasPosition,
  layout: CanvasLayout,
  viewport: ViewportSize,
): CanvasPosition {
  return {
    x: Math.max(0, Math.min(layout.width - viewport.width,
      (center.x - layout.minX) * layout.zoom + layout.offsetX - viewport.width / 2)),
    y: Math.max(0, Math.min(layout.height - viewport.height,
      (center.y - layout.minY) * layout.zoom + layout.offsetY - viewport.height / 2)),
  };
}
