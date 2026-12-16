export const WORKFLOW_NODE_WIDTH = 200;
export const WORKFLOW_NODE_HEIGHT = 74;

const MIN_CANVAS_WIDTH = 1480;
const MIN_CANVAS_HEIGHT = 660;
const CONTENT_PADDING = 24;

type CanvasPosition = Readonly<{ x: number; y: number }>;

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
      maxY = Math.max(maxY, Math.ceil(y + WORKFLOW_NODE_HEIGHT + CONTENT_PADDING));
    }
  }

  return { minX, minY, width: maxX - minX, height: maxY - minY };
}
