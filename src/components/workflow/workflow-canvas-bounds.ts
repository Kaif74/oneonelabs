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
