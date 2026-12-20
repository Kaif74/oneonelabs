"use client";

import * as React from "react";
import Link from "next/link";
import {
  Bot,
  GitBranch,
  GripVertical,
  History,
  Loader2,
  Maximize2,
  Minus,
  PhoneForwarded,
  Play,
  Plus,
  Redo2,
  Save,
  Square,
  Undo2,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";
import {
  getAvailableWorkflowNodePosition,
  getRenderableWorkflowNodes,
  getWorkflowCanvasBounds,
  getWorkflowCanvasLayout,
  getWorkflowFitZoom,
  getWorkflowGraphBounds,
  getWorkflowScrollForCenter,
  getWorkflowViewCenter,
  getWorkflowZoomStep,
  WORKFLOW_DEFAULT_ZOOM,
  WORKFLOW_NODE_HEIGHT as NODE_HEIGHT,
  WORKFLOW_NODE_WIDTH as NODE_WIDTH,
} from "./workflow-canvas-bounds";
import type {
  CallerTextOperator,
  Tool,
  ToolResultCondition,
  ToolValueOperator,
  WorkflowCondition,
  WorkflowEdge,
  WorkflowNode,
  WorkflowNodeKind,
  WorkflowValidationIssue,
} from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/input";
import { ApiError, getAgentWorkflow, listTools, updateAgentWorkflow, type Workflow } from "@/lib/oneone-api";
import {
  isWorkflowStepInstructionKey,
  readWorkflowStepInstructions,
  readWorkflowStepTool,
  workflowEditorFor,
  writeWorkflowStepInstructions,
  writeWorkflowStepTool,
} from "@/lib/workflow-draft";
import { cn } from "@/lib/utils";
import { WorkflowSimulator } from "./workflow-simulator";

const EMPTY_WORKFLOW_NODES: WorkflowNode[] = [];
const EMPTY_WORKFLOW_EDGES: WorkflowEdge[] = [];
const EMPTY_CANVAS_VIEWPORT = { width: 0, height: 0 };
const DEFAULT_CANVAS_VIEW = { mode: "manual", zoom: WORKFLOW_DEFAULT_ZOOM } as const;
type CanvasView = { mode: "manual"; zoom: number } | { mode: "fit" };

function CanvasSurface({ bounds, layout, children }: {
  bounds: ReturnType<typeof getWorkflowCanvasBounds>;
  layout: ReturnType<typeof getWorkflowCanvasLayout>;
  children: React.ReactNode;
}) {
  return (
    // Clip the unscaled paint layer; only its scaled footprint should scroll.
    <div className="relative overflow-hidden" style={{ width: layout.width, height: layout.height }}>
      <div
        className="absolute origin-top-left"
        style={{
          left: layout.offsetX,
          top: layout.offsetY,
          width: bounds.width,
          height: bounds.height,
          transform: `scale(${layout.zoom})`,
        }}
      >
        {children}
      </div>
    </div>
  );
}

const CALLER_TEXT_OPERATORS: CallerTextOperator[] = [
  "contains",
  "equals",
  "starts_with",
  "ends_with",
];

const TOOL_OPERATORS: ToolValueOperator[] = [
  "equals",
  "not_equals",
  "contains",
  "greater_than",
  "greater_or_equal",
  "less_than",
  "less_or_equal",
  "exists",
];

const kindStyles: Record<
  WorkflowNodeKind,
  { icon: typeof Bot; label: string; iconBox: string; border: string }
> = {
  trigger: {
    icon: Play,
    label: "Trigger",
    iconBox: "bg-[#eef7ef] text-[#237a43]",
    border: "border-[#d5ead9]",
  },
  agent: {
    icon: Bot,
    label: "Agent",
    iconBox: "bg-[#f5f4f0] text-[#3f3f3a]",
    border: "border-border",
  },
  tool: {
    icon: Wrench,
    label: "Tool",
    iconBox: "bg-[#eef3ff] text-[#2d5bb8]",
    border: "border-[#dbe5fb]",
  },
  logic: {
    icon: GitBranch,
    label: "Logic",
    iconBox: "bg-[#fdf6e9] text-[#8a6114]",
    border: "border-[#f0e2c5]",
  },
  transfer: {
    icon: PhoneForwarded,
    label: "Transfer",
    iconBox: "bg-[#f4eeff] text-[#6d3fc0]",
    border: "border-[#e6dbf9]",
  },
  end: {
    icon: Square,
    label: "End",
    iconBox: "bg-[#f5f4f0] text-[#5f5f59]",
    border: "border-border",
  },
};

function edgePath(source: WorkflowNode, target: WorkflowNode) {
  const sameColumn = Math.abs(source.x - target.x) < 20;
  if (sameColumn) {
    const x = source.x + NODE_WIDTH / 2;
    const y1 = source.y + NODE_HEIGHT;
    const y2 = target.y;
    const mid = (y1 + y2) / 2;
    return {
      d: `M ${x} ${y1} C ${x} ${mid}, ${x} ${mid}, ${x} ${y2}`,
      labelX: x + 8,
      labelY: mid,
    };
  }
  const x1 = source.x + NODE_WIDTH;
  const y1 = source.y + NODE_HEIGHT / 2;
  const x2 = target.x;
  const y2 = target.y + NODE_HEIGHT / 2;
  const midX = (x1 + x2) / 2;
  return {
    d: `M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}`,
    labelX: midX,
    labelY: (y1 + y2) / 2 - 7,
  };
}

function readCondition(value: unknown): WorkflowCondition | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const raw = value as Record<string, unknown>;
  if (raw.type === "always") return { type: "always" };
  if (raw.type === "caller_text" && typeof raw.value === "string") {
    return {
      type: "caller_text",
      operator: CALLER_TEXT_OPERATORS.includes(raw.operator as CallerTextOperator)
        ? (raw.operator as CallerTextOperator)
        : "contains",
      value: raw.value,
      case_sensitive: raw.case_sensitive === true,
    };
  }
  if (raw.type === "tool_result" && typeof raw.tool === "string") {
    return {
      type: "tool_result",
      tool: raw.tool,
      status: raw.status === "success" || raw.status === "error" ? raw.status : null,
      field: typeof raw.field === "string" ? raw.field : null,
      operator: TOOL_OPERATORS.includes(raw.operator as ToolValueOperator)
        ? (raw.operator as ToolValueOperator)
        : "equals",
      value:
        typeof raw.value === "string" ||
        typeof raw.value === "number" ||
        typeof raw.value === "boolean"
          ? raw.value
          : null,
    };
  }
  return null;
}

function parseLiteral(raw: string): string | number | boolean | null {
  const value = raw.trim();
  if (value === "") return null;
  if (value === "true") return true;
  if (value === "false") return false;
  if (value === "null") return null;
  try {
    const parsed: unknown = JSON.parse(value);
    if (typeof parsed === "string") return parsed;
    if (typeof parsed === "number" && Number.isFinite(parsed)) return parsed;
  } catch {
    // Unquoted text is also accepted as a string.
  }
  return raw;
}

function literalText(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value);
}

function conditionSummary(condition: WorkflowCondition | null | undefined): string {
  if (!condition) return "Fallback";
  if (condition.type === "always") return "Always";
  if (condition.type === "caller_text") {
    return `Text ${condition.operator.replaceAll("_", " ")} "${condition.value}"`;
  }
  const parts = [`${condition.tool}`];
  if (condition.status) parts.push(condition.status);
  if (condition.field) parts.push(condition.field);
  parts.push(condition.operator.replaceAll("_", " "));
  if (condition.operator !== "exists") parts.push(literalText(condition.value));
  return parts.join(" ");
}

function edgeDisplayLabel(edge: WorkflowEdge): string {
  const label = edge.label?.trim() || conditionSummary(edge.condition);
  return label.length > 24 ? `${label.slice(0, 23)}…` : label;
}

function NativeSelect({
  className,
  children,
  ...props
}: React.ComponentProps<"select">) {
  return (
    <select
      className={cn(
        "h-8 w-full rounded-lg border border-border bg-surface px-2 text-xs text-foreground outline-none transition focus:border-border-strong focus:ring-2 focus:ring-[#e9e8e3] disabled:cursor-not-allowed disabled:opacity-50",
        className
      )}
      {...props}
    >
      {children}
    </select>
  );
}

type ConditionType = "default" | WorkflowCondition["type"];

function ConditionEditor({
  value,
  onChange,
  tools,
  allowed,
  defaultTool,
  label = "Condition",
}: {
  value: WorkflowCondition | null;
  onChange: (condition: WorkflowCondition | null) => void;
  tools: Tool[];
  allowed: Array<Exclude<WorkflowCondition["type"], "always"> | "always">;
  defaultTool?: string;
  label?: string;
}) {
  const current: ConditionType = value?.type ?? "default";
  const [literalDraft, setLiteralDraft] = React.useState<string | null>(null);

  function changeType(type: ConditionType) {
    if (type === "default") {
      onChange(null);
      return;
    }
    if (type === "always") {
      onChange({ type: "always" });
      return;
    }
    if (type === "caller_text") {
      onChange({ type: "caller_text", operator: "contains", value: "" });
      return;
    }
    const tool = defaultTool || tools[0]?.name || "";
    onChange({
      type: "tool_result",
      tool,
      status: "success",
      field: null,
      operator: "equals",
      value: null,
    });
  }

  function updateToolResult(patch: Partial<ToolResultCondition>) {
    if (value?.type !== "tool_result") return;
    onChange({ ...value, ...patch });
  }

  return (
    <div className="space-y-2 rounded-lg border border-border bg-surface-subtle/50 p-2.5">
      <Field label={label}>
        <NativeSelect value={current} onChange={(event) => changeType(event.target.value as ConditionType)}>
          <option value="default">Default</option>
          {allowed.includes("always") ? <option value="always">Always</option> : null}
          {allowed.includes("caller_text") ? (
            <option value="caller_text">Caller text</option>
          ) : null}
          {allowed.includes("tool_result") ? (
            <option value="tool_result">Tool result</option>
          ) : null}
        </NativeSelect>
      </Field>

      {value?.type === "caller_text" ? (
        <>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Operator">
              <NativeSelect
                value={value.operator}
                onChange={(event) =>
                  onChange({
                    ...value,
                    operator: event.target.value as CallerTextOperator,
                  })
                }
              >
                {CALLER_TEXT_OPERATORS.map((operator) => (
                  <option key={operator} value={operator}>
                    {operator.replaceAll("_", " ")}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <Field label="Value">
              <Input
                value={value.value}
                onChange={(event) => onChange({ ...value, value: event.target.value })}
                className="h-8 text-xs"
                placeholder="e.g. Friday"
              />
            </Field>
          </div>
          <label className="flex items-center gap-2 text-[11px] text-muted-foreground">
            <input
              type="checkbox"
              checked={value.case_sensitive === true}
              onChange={(event) =>
                onChange({ ...value, case_sensitive: event.target.checked })
              }
            />
            Case sensitive
          </label>
        </>
      ) : null}

      {value?.type === "tool_result" ? (
        <>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Tool">
              <NativeSelect
                value={value.tool || defaultTool || ""}
                onChange={(event) => updateToolResult({ tool: event.target.value })}
              >
                <option value="">Select a tool</option>
                {tools.map((tool) => (
                  <option key={tool.id} value={tool.name}>
                    {tool.name}
                  </option>
                ))}
              </NativeSelect>
            </Field>
            <Field label="Status">
              <NativeSelect
                value={value.status ?? ""}
                onChange={(event) =>
                  updateToolResult({
                    status:
                      event.target.value === "success" || event.target.value === "error"
                        ? event.target.value
                        : null,
                  })
                }
              >
                <option value="">Any status</option>
                <option value="success">Success</option>
                <option value="error">Error</option>
              </NativeSelect>
            </Field>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Result field" hint="dotted path">
              <Input
                value={value.field ?? ""}
                onChange={(event) =>
                  updateToolResult({ field: event.target.value || null })
                }
                className="h-8 text-xs"
                placeholder="e.g. booking.status"
              />
            </Field>
            <Field label="Operator">
              <NativeSelect
                value={value.operator}
                onChange={(event) =>
                  updateToolResult({
                    operator: event.target.value as ToolValueOperator,
                  })
                }
              >
                {TOOL_OPERATORS.map((operator) => (
                  <option key={operator} value={operator}>
                    {operator.replaceAll("_", " ")}
                  </option>
                ))}
              </NativeSelect>
            </Field>
          </div>
          {value.operator !== "exists" ? (
            <Field label="Value" hint={'Use quotes for text like "true" or "00123"'}>
              <Input
                value={literalDraft ?? JSON.stringify(value.value)}
                onChange={(event) => {
                  const raw = event.target.value;
                  setLiteralDraft(raw);
                  updateToolResult({ value: parseLiteral(raw) });
                }}
                onBlur={() => setLiteralDraft(null)}
                className="h-8 text-xs"
                placeholder="Typed literal"
              />
            </Field>
          ) : null}
        </>
      ) : null}

      {value?.type === "always" ? (
        <p className="text-[11px] text-muted-foreground">
          This branch matches after higher-priority conditioned branches.
        </p>
      ) : null}
      {!value ? (
        <p className="text-[11px] text-muted-foreground">
          Uses the default: agent/transfer advances automatically; a tool advances on its
          current-turn success; an edge is the fallback branch.
        </p>
      ) : null}
    </div>
  );
}

export function WorkflowView({ agentId, draftScope, canSimulateRouting = false }: {
  agentId: string; draftScope?: string; canSimulateRouting?: boolean;
}) {
  const editor = React.useMemo(() => workflowEditorFor<Workflow>(draftScope), [draftScope]);
  const activeEditor = React.useRef<typeof editor | null>(null);
  const workflowHeading = React.useRef<HTMLSpanElement>(null);
  const canvasScrollport = React.useRef<HTMLDivElement>(null);
  const initiallyPositionedAgent = React.useRef<string | null>(null);
  const pendingZoomCenter = React.useRef<{ x: number; y: number } | null>(null);
  const [viewport, setViewport] = React.useState(EMPTY_CANVAS_VIEWPORT);
  const [camera, setCamera] = React.useState<{ agentId: string; view: CanvasView } | null>(null);
  const state = React.useSyncExternalStore(editor.subscribe, editor.getSnapshot, editor.getServerSnapshot);
  const [tools, setTools] = React.useState<Tool[]>([]);
  const [selectedId, setSelectedId] = React.useState<string | null>(null);
  const [discardOpen, setDiscardOpen] = React.useState(false);
  const [discarding, setDiscarding] = React.useState(false);
  const [discardError, setDiscardError] = React.useState<string | null>(null);
  const { loading, saving, error } = state;
  const { nodes = EMPTY_WORKFLOW_NODES, edges = EMPTY_WORKFLOW_EDGES, schemaVersion = 1, validationIssues: issues = [] } = state.workflow ?? {};
  const ready = Boolean(state.workflow) && !loading;
  const saved = !state.dirty;
  const conflicted = error?.kind === "conflict";
  const instructionsId = React.useId();
  const toolId = React.useId();

  const refresh = React.useCallback(() => editor.load(() => getAgentWorkflow(agentId)), [agentId, editor]);

  React.useEffect(() => {
    activeEditor.current = editor;
    void refresh();
    return () => {
      if (activeEditor.current === editor) activeEditor.current = null;
    };
  }, [editor, refresh]);

  React.useEffect(() => {
    if (!agentId) return;
    let active = true;
    void listTools(agentId)
      .then((items) => {
        if (active) setTools(items);
      })
      .catch(() => {
        // Tool selection stays empty; validation surfaces unavailable references on save.
      });
    return () => {
      active = false;
    };
  }, [agentId]);

  const selected = nodes.find((node) => node.id === selectedId) ?? nodes[0] ?? null;
  const canvasNodes = React.useMemo(() => getRenderableWorkflowNodes(nodes), [nodes]);
  const nodeById = React.useMemo(() => new Map(canvasNodes.map((node) => [node.id, node])), [canvasNodes]);
  const workspaceBounds = React.useMemo(() => getWorkflowCanvasBounds(canvasNodes), [canvasNodes]);
  const graphBounds = React.useMemo(() => getWorkflowGraphBounds(canvasNodes), [canvasNodes]);
  const outgoing = selected ? edges.filter((edge) => edge.from === selected.id) : [];
  const canvasView = camera?.agentId === agentId && canvasNodes.length ? camera.view : DEFAULT_CANVAS_VIEW;
  const fitZoom = getWorkflowFitZoom(graphBounds, viewport);
  const canvasZoom = canvasView.mode === "fit" ? fitZoom : canvasView.zoom;
  const canvasBounds = canvasView.mode === "fit" ? graphBounds : workspaceBounds;
  const canvasLayout = getWorkflowCanvasLayout(canvasBounds, viewport, canvasZoom);
  const canZoomOut = getWorkflowZoomStep(canvasZoom, -1, fitZoom) < canvasZoom;
  const canZoomIn = getWorkflowZoomStep(canvasZoom, 1, fitZoom) > canvasZoom;
  const zoomLabel = canvasZoom < 0.01 ? "<1%" : `${Math.round(canvasZoom * 100)}%`;

  React.useLayoutEffect(() => {
    const scrollport = canvasScrollport.current;
    if (!ready || !scrollport) return;
    function measure() {
      if (!scrollport) return;
      const width = scrollport.clientWidth;
      const height = scrollport.clientHeight;
      setViewport((current) => (
        current.width === width && current.height === height ? current : { width, height }
      ));
    }
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(scrollport);
    return () => observer.disconnect();
  }, [ready]);

  React.useLayoutEffect(() => {
    const scrollport = canvasScrollport.current;
    const entry = canvasNodes.find((node) => node.kind === "trigger") ?? canvasNodes[0];
    if (!ready || !scrollport || !entry || initiallyPositionedAgent.current === agentId) return;
    initiallyPositionedAgent.current = agentId;

    // Reveal an offscreen entry on first load only. Later edits and navigation
    // stay in the view selected by the user.
    const x = entry.x - workspaceBounds.minX;
    const y = entry.y - workspaceBounds.minY;
    if (x < scrollport.scrollLeft || x + NODE_WIDTH > scrollport.scrollLeft + scrollport.clientWidth) {
      scrollport.scrollLeft = Math.max(0, x - 24);
    }
    if (y < scrollport.scrollTop || y + NODE_HEIGHT > scrollport.scrollTop + scrollport.clientHeight) {
      scrollport.scrollTop = Math.max(0, y - 24);
    }
  }, [agentId, canvasNodes, ready, workspaceBounds]);

  React.useLayoutEffect(() => {
    const scrollport = canvasScrollport.current;
    const center = pendingZoomCenter.current;
    if (!scrollport || !center) return;
    pendingZoomCenter.current = null;
    const size = { width: scrollport.clientWidth, height: scrollport.clientHeight };
    const position = getWorkflowScrollForCenter(
      center, getWorkflowCanvasLayout(canvasBounds, size, canvasZoom), size,
    );
    scrollport.scrollLeft = position.x;
    scrollport.scrollTop = position.y;
  }, [canvasBounds, canvasZoom]);

  function zoomCanvas(direction: -1 | 1) {
    const scrollport = canvasScrollport.current;
    if (!scrollport || !canvasNodes.length) return;
    const zoom = getWorkflowZoomStep(canvasZoom, direction, fitZoom);
    if (zoom === canvasZoom) return;
    const size = { width: scrollport.clientWidth, height: scrollport.clientHeight };
    pendingZoomCenter.current = getWorkflowViewCenter(
      getWorkflowCanvasLayout(canvasBounds, size, canvasZoom),
      size,
      { x: scrollport.scrollLeft, y: scrollport.scrollTop },
    );
    setCamera({ agentId, view: { mode: "manual", zoom } });
  }

  function setNodes(update: (current: WorkflowNode[]) => WorkflowNode[]) {
    editor.edit((state) => ({ ...state, nodes: update(state.nodes) }));
  }

  function insertNode(node: Omit<WorkflowNode, "x" | "y">, nearId?: string) {
    // Read the current editor snapshot so consecutive insertions also reserve
    // cards added since the last React render.
    const draft = editor.getSnapshot();
    if (!draft.workflow || draft.loading) return;
    const rendered = getRenderableWorkflowNodes(draft.workflow.nodes);
    const near = nearId === undefined ? undefined : rendered.find((candidate) => candidate.id === nearId);
    const position = getAvailableWorkflowNodePosition(rendered, near);
    if (!position) {
      toast.error("No space to add another node to this workflow.");
      return;
    }
    setNodes((current) => [...current, { ...node, ...position }]);
    setSelectedId(node.id);
  }

  function setEdges(update: (current: WorkflowEdge[]) => WorkflowEdge[]) {
    editor.edit((state) => ({ ...state, edges: update(state.edges) }));
  }

  function updateInstructions(value: string) {
    if (!selected) return;
    setNodes((current) =>
      current.map((node) =>
        node.id === selected.id
          ? { ...node, config: writeWorkflowStepInstructions(node.config, value) }
          : node
      )
    );
  }

  function updateConfig(key: string, value: unknown) {
    if (!selected) return;
    setNodes((current) =>
      current.map((node) => {
        if (node.id !== selected.id) return node;
        const config = { ...node.config };
        if (value === undefined) {
          delete config[key];
        } else {
          config[key] = value;
        }
        return { ...node, config };
      })
    );
  }

  function updateSelected(patch: Partial<WorkflowNode>) {
    if (!selected) return;
    setNodes((current) =>
      current.map((node) => (node.id === selected.id ? { ...node, ...patch } : node))
    );
  }

  function updateTool(name: string) {
    if (!selected) return;
    setNodes((current) =>
      current.map((node) => {
        if (node.id !== selected.id) return node;
        const config = writeWorkflowStepTool(node.config, name);
        if (readCondition(node.config.completion)?.type === "tool_result") {
          config.completion = {
            ...(node.config.completion as Record<string, unknown>),
            tool: name,
          };
        }
        return { ...node, config };
      })
    );
  }

  function updateEdge(edgeId: string, patch: Partial<WorkflowEdge>) {
    setEdges((current) =>
      current.map((edge) => (edge.id === edgeId ? { ...edge, ...patch } : edge))
    );
  }

  function addEdge() {
    if (!selected) return;
    const target = nodes.find((node) => node.id !== selected.id);
    if (!target) {
      toast.error("Add another node before creating a branch.");
      return;
    }
    const edge: WorkflowEdge = {
      id: `edge_${Math.random().toString(36).slice(2, 8)}`,
      from: selected.id,
      to: target.id,
      label: "",
      priority: outgoing.length,
      condition: null,
    };
    setEdges((current) => [...current, edge]);
  }

  function removeEdge(edgeId: string) {
    setEdges((current) => current.filter((edge) => edge.id !== edgeId));
  }

  async function save() {
    const result = await editor.save(
      (draft) => updateAgentWorkflow(agentId, draft.nodes, draft.edges, draft.revision),
      (cause) => cause instanceof ApiError &&
        cause.status === 409 && cause.code === "workflow_revision_conflict",
    );
    if (activeEditor.current !== editor || result.kind === "ignored" || result.kind === "conflict") return;
    if (result.kind === "failed") {
      toast.error("Could not save the workflow", { description: result.message });
      return;
    }
    if (result.kind === "edited") {
      toast.info("Earlier changes saved", {
        description: "Your newer changes are still unsaved.",
      });
      return;
    }
    const errors = result.workflow.validationIssues.filter((issue) => issue.severity === "error");
    if (errors.length) {
      toast.warning("Workflow saved with validation errors", { description: errors[0].message });
    } else {
      toast.success("Workflow saved");
    }
  }

  function downloadLocalDraft() {
    const current = editor.getSnapshot().workflow;
    if (!current) return;
    const body = JSON.stringify({
      schema_version: current.schemaVersion,
      expected_revision: current.revision,
      nodes: current.nodes,
      edges: current.edges,
    }, null, 2);
    const url = URL.createObjectURL(new Blob([body], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "workflow-unsaved-draft.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  function changeDiscardOpen(open: boolean) {
    if (discarding) return;
    setDiscardError(null);
    setDiscardOpen(open);
  }

  async function discardLocalDraft() {
    if (discarding) return;
    setDiscardError(null);
    setDiscarding(true);
    try {
      const loaded = await editor.discardConflict(() => getAgentWorkflow(agentId));
      if (activeEditor.current !== editor) return;
      if (loaded) {
        setDiscardOpen(false);
        toast.success("Latest saved workflow loaded");
      } else {
        setDiscardError("Your unsaved draft changed. Nothing was discarded.");
      }
    } catch {
      if (activeEditor.current === editor) {
        setDiscardError("Could not load the latest workflow. Your edits are still here.");
      }
    } finally {
      if (activeEditor.current === editor) setDiscarding(false);
    }
  }

  function addNode(kind: WorkflowNodeKind) {
    const style = kindStyles[kind];
    insertNode({
      id: `${kind}_${Math.random().toString(36).slice(2, 8)}`,
      kind,
      title: `New ${style.label.toLowerCase()}`,
      subtitle: "",
      config: {},
    });
  }

  function duplicateSelected() {
    if (!selected) return;
    insertNode({
      ...selected,
      id: `${selected.kind}_${Math.random().toString(36).slice(2, 8)}`,
      title: `${selected.title} copy`,
      config: { ...selected.config },
    }, selected.id);
  }

  function deleteSelected() {
    if (!selected) return;
    editor.edit((state) => ({
      ...state,
      nodes: state.nodes.filter((node) => node.id !== selected.id),
      edges: state.edges.filter((edge) => edge.from !== selected.id && edge.to !== selected.id),
    }));
    setSelectedId(nodes.find((node) => node.id !== selected.id)?.id ?? null);
  }

  const completion = selected ? readCondition(selected.config.completion) : null;
  const selectedTool = selected?.kind === "tool" ? readWorkflowStepTool(selected.config) : "";
  const advancedEntries = selected
    ? Object.entries(selected.config).filter(
        ([key]) =>
          key !== "completion" &&
          !(selected.kind === "agent" && isWorkflowStepInstructionKey(key)) &&
          !(selected.kind === "tool" && (key === "tool" || key === "name"))
      )
    : [];
  const errorCount = ready ? issues.filter((issue) => issue.severity === "error").length : 0;

  return (
    <PageShell>
      <PageHeader
        title={<span ref={workflowHeading} tabIndex={-1}>Workflow</span>}
        description="Edit step guidance, tool conditions, and how the call moves between nodes."
        actions={
          <div className="flex max-w-[calc(100vw-2.5rem)] flex-wrap items-center gap-2 sm:max-w-none">
            {ready ? <Badge variant={errorCount ? "danger" : "outline"}>
              {errorCount ? `${errorCount} error${errorCount === 1 ? "" : "s"}` : `Contract v${schemaVersion}`}
            </Badge> : null}
            <Button variant="secondary" size="sm" asChild>
              <Link href={agentId ? `/agents/${agentId}/versions` : "/agents"}>
                <History className="size-3.5" /> Version history
              </Link>
            </Button>
            <WorkflowSimulator key={JSON.stringify([agentId, draftScope, canSimulateRouting])}
              agentId={agentId} allowed={canSimulateRouting} dirtyDraft={!saved}
              savedDraftUnavailable={ready && (schemaVersion !== 2 || (saved && nodes.length === 0))} />
            <Button
              variant="primary"
              size="sm"
              onClick={() => void save()}
              disabled={!ready || saving || saved || conflicted}
            >
              {saving ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              {saving ? "Saving…" : !ready ? "Save changes" : saved ? "Saved" : "Save changes"}
            </Button>
          </div>
        }
      />

      {conflicted ? (
        <div className="mb-4 space-y-2 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <p role="alert">
            A newer version of this workflow was saved. Your unsaved edits are still in this tab.
            Open the saved workflow in another tab to reapply your changes, or download a copy.
          </p>
          <Dialog open={discardOpen} onOpenChange={changeDiscardOpen}>
            <div className="flex flex-wrap gap-2">
              <Button variant="secondary" size="xs" asChild>
                <a href={`/agents/${encodeURIComponent(agentId)}/workflow`} target="_blank" rel="noopener">
                  Open latest in new tab
                </a>
              </Button>
              <Button variant="secondary" size="xs" onClick={downloadLocalDraft}>
                Download unsaved draft
              </Button>
              <DialogTrigger asChild>
                <Button variant="ghost" size="xs">Discard and load latest</Button>
              </DialogTrigger>
            </div>
            <DialogContent
              size="sm"
              aria-busy={discarding}
              onCloseAutoFocus={(event) => {
                // A successful reload removes the conflict banner and trigger.
                // A canceled recovery instead returns to the Radix trigger.
                if (editor.getSnapshot().error?.kind === "conflict") return;
                event.preventDefault();
                workflowHeading.current?.focus();
              }}
            >
              <DialogHeader>
                <DialogTitle>Discard unsaved workflow edits?</DialogTitle>
                <DialogDescription>
                  This replaces the changes in this tab with the latest saved workflow.
                  Download your unsaved draft first if you want to keep a copy.
                </DialogDescription>
              </DialogHeader>
              {discardError ? (
                <DialogBody>
                  <p role="alert" className="text-xs text-danger">{discardError}</p>
                </DialogBody>
              ) : null}
              <DialogFooter>
                <DialogClose asChild>
                  <Button
                    variant="secondary"
                    size="sm"
                    aria-disabled={discarding}
                    className="aria-disabled:opacity-45"
                  >
                    Keep editing
                  </Button>
                </DialogClose>
                <Button
                  variant="danger"
                  size="sm"
                  onClick={() => void discardLocalDraft()}
                  aria-disabled={discarding}
                  className="aria-disabled:opacity-45"
                >
                  {discarding ? "Loading…" : "Discard and load"}
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
        </div>
      ) : error ? (
        <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <span role="alert">
            {error.kind === "save" ? "Your edits are still here. " : "Could not load the workflow. "}
            {error.message}
          </span>
          <Button
            variant="secondary"
            size="xs"
            disabled={loading || saving || (error.kind === "save" && !ready)}
            onClick={() => void (error.kind === "save" ? save() : refresh())}
          >
            {error.kind === "save" ? "Retry save" : "Retry load"}
          </Button>
        </div>
      ) : null}

      {ready && issues.length ? (
        <Card className="mb-5">
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Validation</CardTitle>
              <CardDescription>
                {saved ? "Publishing or starting a session is blocked while any error remains." :
                  "These results are for the last saved draft. Save your changes to refresh validation."}
              </CardDescription>
            </div>
          </CardHeader>
          <CardContent className="space-y-2">
            {issues.map((issue, index) => (
              <div
                key={`${issue.code}-${issue.nodeId ?? issue.edgeId ?? index}`}
                className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle/40 px-2.5 py-2"
              >
                <Badge variant={issue.severity === "error" ? "danger" : "warning"}>
                  {issue.severity}
                </Badge>
                <div className="min-w-0 flex-1">
                  <p className="text-[11px] text-foreground">{issue.message}</p>
                  <p className="mt-0.5 font-mono text-[9px] text-subtle-foreground">
                    {issue.code}
                    {issue.nodeId ? ` · node ${issue.nodeId}` : ""}
                    {issue.edgeId ? ` · edge ${issue.edgeId}` : ""}
                  </p>
                </div>
                {issue.nodeId && nodeById.has(issue.nodeId) ? (
                  <Button
                    variant="ghost"
                    size="xs"
                    onClick={() => setSelectedId(issue.nodeId ?? null)}
                  >
                    Select
                  </Button>
                ) : null}
              </div>
            ))}
          </CardContent>
        </Card>
      ) : null}

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Loading workflow...
        </div>
      ) : ready ? (
        <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
          <Card className="overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
              <div className="flex items-center gap-1">
                <Button variant="ghost" size="icon-sm" aria-label="Undo" disabled>
                  <Undo2 className="size-3.5" />
                </Button>
                <Button variant="ghost" size="icon-sm" aria-label="Redo" disabled>
                  <Redo2 className="size-3.5" />
                </Button>
                <span className="mx-1 h-4 w-px bg-border" />
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="Zoom out"
                  disabled={!canvasNodes.length || !canZoomOut}
                  onClick={() => zoomCanvas(-1)}
                >
                  <Minus className="size-3.5" />
                </Button>
                <output
                  aria-label="Canvas zoom"
                  className="w-10 text-center font-mono text-[10px] text-muted-foreground"
                >
                  {zoomLabel}
                </output>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="Zoom in"
                  disabled={!canvasNodes.length || !canZoomIn}
                  onClick={() => zoomCanvas(1)}
                >
                  <Plus className="size-3.5" />
                </Button>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label="Fit view"
                  aria-pressed={canvasView.mode === "fit" && canvasNodes.length > 0}
                  disabled={!canvasNodes.length}
                  onClick={() => setCamera({ agentId, view: { mode: "fit" } })}
                >
                  <Maximize2 className="size-3.5" />
                </Button>
              </div>
              <div className="flex items-center gap-1.5">
                <Badge variant={saved ? "success" : "warning"} dot>
                  {saved ? "All changes saved" : "Unsaved changes"}
                </Badge>
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => addNode("agent")}
                  disabled={!agentId}
                >
                  <Plus className="size-3" /> Add node
                </Button>
              </div>
            </div>
            <div
              ref={canvasScrollport}
              role="region"
              aria-label="Workflow canvas"
              tabIndex={canvasNodes.length ? 0 : undefined}
              className="dot-grid relative overflow-auto bg-[#fbfaf7] [overflow-anchor:none]"
              style={{ height: canvasNodes.length ? 660 : undefined }}
            >
              {nodes.length === 0 ? (
                <div className="flex min-h-[420px] flex-col items-center justify-center gap-2 p-10 text-center">
                  <GitBranch className="size-6 text-subtle-foreground" />
                  <p className="text-xs font-medium">No workflow nodes yet</p>
                  <p className="max-w-xs text-[11px] text-muted-foreground">
                    Add a trigger, agent, tool, logic branch, transfer, or end node, then save the
                    flow.
                  </p>
                  <Button variant="primary" size="sm" onClick={() => addNode("trigger")}>
                    <Plus className="size-3.5" /> Add trigger
                  </Button>
                </div>
              ) : (
                <CanvasSurface bounds={canvasBounds} layout={canvasLayout}>
                  <svg
                    className="pointer-events-none absolute inset-0"
                    width={canvasBounds.width}
                    height={canvasBounds.height}
                    viewBox={`${canvasBounds.minX} ${canvasBounds.minY} ${canvasBounds.width} ${canvasBounds.height}`}
                    aria-hidden
                  >
                    <defs>
                      <marker
                        id="workflow-arrow"
                        viewBox="0 0 10 10"
                        refX="9"
                        refY="5"
                        markerWidth="6"
                        markerHeight="6"
                        orient="auto-start-reverse"
                      >
                        <path d="M 0 0 L 10 5 L 0 10 z" fill="#b9b8b1" />
                      </marker>
                    </defs>
                    {edges.map((edge) => {
                      const source = nodeById.get(edge.from);
                      const target = nodeById.get(edge.to);
                      if (!source || !target) return null;
                      const path = edgePath(source, target);
                      const label = edgeDisplayLabel(edge);
                      const width = Math.max(44, Math.min(140, label.length * 5 + 10));
                      return (
                        <g key={edge.id}>
                          <path
                            d={path.d}
                            fill="none"
                            stroke="#c9c8c2"
                            strokeWidth="1.5"
                            markerEnd="url(#workflow-arrow)"
                          />
                          {label ? (
                            <g>
                              <rect
                                x={path.labelX - width / 2}
                                y={path.labelY - 8}
                                width={width}
                                height="16"
                                rx="4"
                                fill="#fff"
                                stroke="#e8e7e3"
                              />
                              <text
                                x={path.labelX}
                                y={path.labelY + 3}
                                textAnchor="middle"
                                fontSize="9"
                                fill="#71716d"
                              >
                                {label}
                              </text>
                            </g>
                          ) : null}
                        </g>
                      );
                    })}
                  </svg>

                  {canvasNodes.map((node) => {
                    const style = kindStyles[node.kind];
                    const Icon = style.icon;
                    const active = node.id === selected?.id;
                    return (
                      <button
                        key={node.id}
                        type="button"
                        onClick={() => setSelectedId(node.id)}
                        className={cn(
                          "absolute rounded-xl border bg-surface px-3 py-2.5 text-left shadow-[0_2px_6px_-2px_rgba(20,20,19,0.08)] transition hover:-translate-y-px hover:shadow-[0_8px_18px_-8px_rgba(20,20,19,0.2)]",
                          style.border,
                          active && "ring-2 ring-foreground/70 ring-offset-2 ring-offset-[#fbfaf7]"
                        )}
                        style={{
                          left: node.x - canvasBounds.minX,
                          top: node.y - canvasBounds.minY,
                          width: NODE_WIDTH,
                          height: NODE_HEIGHT,
                        }}
                      >
                        <span className="flex items-start gap-2">
                          <span
                            className={cn(
                              "grid size-7 shrink-0 place-items-center rounded-md",
                              style.iconBox
                            )}
                          >
                            <Icon className="size-3.5" />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-[11px] font-semibold">
                              {node.title}
                            </span>
                            <span className="mt-0.5 block truncate text-[9px] text-muted-foreground">
                              {node.subtitle}
                            </span>
                            <span className="mt-1 flex items-center gap-1 text-[8px] uppercase tracking-wider text-subtle-foreground">
                              {style.label}
                            </span>
                          </span>
                        </span>
                        <span className="absolute -right-[5px] top-1/2 size-2.5 -translate-y-1/2 rounded-full border-2 border-surface bg-[#c9c8c2]" />
                        {node.kind !== "trigger" ? (
                          <span className="absolute -left-[5px] top-1/2 size-2.5 -translate-y-1/2 rounded-full border-2 border-surface bg-[#c9c8c2]" />
                        ) : null}
                      </button>
                    );
                  })}

                  <div className="absolute bottom-4 left-4 rounded-lg border border-border bg-surface/90 px-3 py-2 text-[9px] text-muted-foreground shadow-sm backdrop-blur">
                    <span className="font-medium text-foreground">Pipecat flow</span> · tool calls
                    stream inline with the conversation
                  </div>
                </CanvasSurface>
              )}
            </div>
          </Card>

          <div className="space-y-5">
            <Card>
              <CardHeader className="pb-3">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <GripVertical className="size-3.5 text-subtle-foreground" />
                    {selected?.title ?? "No node selected"}
                  </CardTitle>
                  <CardDescription>
                    {selected ? `${kindStyles[selected.kind].label} node` : "Select a node to edit"}
                  </CardDescription>
                </div>
                {selected ? <Badge variant="outline">{selected.id}</Badge> : null}
              </CardHeader>
              <CardContent className="space-y-3">
                {selected ? (
                  <>
                    <Field label="Title">
                      <Input
                        value={selected.title}
                        onChange={(event) => updateSelected({ title: event.target.value })}
                        className="h-8 text-xs"
                      />
                    </Field>
                    <Field label="Subtitle">
                      <Input
                        value={selected.subtitle}
                        onChange={(event) => updateSelected({ subtitle: event.target.value })}
                        className="h-8 text-xs"
                      />
                    </Field>

                    {selected.kind === "agent" ? (
                      <div className="space-y-1.5">
                        <label htmlFor={instructionsId} className="text-xs font-medium text-foreground">
                          Instructions
                        </label>
                        <Textarea
                          id={instructionsId}
                          aria-describedby={`${instructionsId}-help`}
                          value={readWorkflowStepInstructions(selected.config)}
                          onChange={(event) => updateInstructions(event.target.value)}
                          placeholder="Add guidance for this step, for example: Confirm the caller’s preferred appointment time."
                          className="min-h-20 text-[11px]"
                        />
                        <p id={`${instructionsId}-help`} className="text-[11px] leading-relaxed text-muted-foreground">
                          These instructions are added to the agent’s existing prompt for this step.
                          The agent keeps its configured model and available tools.
                        </p>
                      </div>
                    ) : null}

                    {selected.kind === "tool" ? (
                      <div className="space-y-1.5">
                        <label htmlFor={toolId} className="text-xs font-medium text-foreground">
                          Tool
                        </label>
                        <NativeSelect
                          id={toolId}
                          aria-describedby={`${toolId}-help`}
                          value={selectedTool}
                          onChange={(event) => updateTool(event.target.value)}
                        >
                          <option value="">Select a tool</option>
                          {selectedTool && !tools.some((tool) => tool.name === selectedTool) ? (
                            <option value={selectedTool}>{selectedTool} (not in tool list)</option>
                          ) : null}
                          {tools.map((tool) => (
                            <option key={tool.id} value={tool.name}>
                              {tool.name}
                            </option>
                          ))}
                        </NativeSelect>
                        <p id={`${toolId}-help`} className="text-[11px] leading-relaxed text-muted-foreground">
                          Names the tool the agent should use when needed and the result the step checks.
                          It does not force the model to call the tool or change which tools are available.
                        </p>
                      </div>
                    ) : null}

                    {selected.kind === "agent" ||
                    selected.kind === "transfer" ||
                    selected.kind === "tool" ? (
                      <ConditionEditor
                        key={selected.id}
                        label="Completion"
                        value={completion}
                        onChange={(condition) => updateConfig("completion", condition ?? undefined)}
                        tools={tools}
                        allowed={
                          selected.kind === "tool"
                            ? ["always", "tool_result"]
                            : ["always", "caller_text"]
                        }
                        defaultTool={
                          selected.kind === "tool" ? selectedTool : undefined
                        }
                      />
                    ) : null}

                    {selected.kind === "tool" ? (
                      <p className="text-[11px] leading-relaxed text-muted-foreground">
                        Default completion waits for a successful result from this tool on the current turn.
                        With Default, add an explicit error branch to handle a failed result. Always still
                        waits for this tool to run, but accepts either status.
                      </p>
                    ) : null}

                    <div className="border-t border-border pt-3">
                      <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                        Configuration
                      </div>
                      <div className="space-y-2.5">
                        {advancedEntries.length === 0 ? (
                          <p className="text-[11px] text-muted-foreground">
                            No additional configuration values on this node.
                          </p>
                        ) : null}
                        {advancedEntries.map(([key, value]) => (
                          <Field key={key} label={key.replaceAll("_", " ")}>
                            {key === "message" ||
                            key === "intents" ||
                            key === "required" ||
                            key === "instructions" ||
                            key === "prompt" ||
                            key === "description" ? (
                              <Textarea
                                value={typeof value === "string" ? value : JSON.stringify(value)}
                                onChange={(event) => updateConfig(key, event.target.value)}
                                className="min-h-14 text-[11px]"
                              />
                            ) : (
                              <Input
                                value={typeof value === "string" ? value : JSON.stringify(value)}
                                onChange={(event) => updateConfig(key, event.target.value)}
                                className="h-8 text-xs"
                              />
                            )}
                          </Field>
                        ))}
                      </div>
                    </div>

                    <div className="border-t border-border pt-3">
                      <div className="mb-2 flex items-center justify-between">
                        <div className="text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                          Branches
                        </div>
                        <Button variant="secondary" size="xs" onClick={addEdge}>
                          <Plus className="size-3" /> Add branch
                        </Button>
                      </div>
                      <div className="space-y-2.5">
                        {outgoing.length === 0 ? (
                          <p className="text-[11px] text-muted-foreground">
                            No outgoing branch. The step waits after completion until a branch is
                            added.
                          </p>
                        ) : null}
                        {outgoing.map((edge) => (
                          <div
                            key={edge.id}
                            className="space-y-2 rounded-lg border border-border p-2.5"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <Badge variant="outline">{edge.id}</Badge>
                              <Button
                                variant="ghost"
                                size="xs"
                                className="text-danger hover:bg-danger-soft hover:text-danger"
                                onClick={() => removeEdge(edge.id)}
                              >
                                Remove
                              </Button>
                            </div>
                            <Field label="Target">
                              <NativeSelect
                                value={edge.to}
                                onChange={(event) =>
                                  updateEdge(edge.id, { to: event.target.value })
                                }
                              >
                                {nodes
                                  .filter((node) => node.id !== selected.id)
                                  .map((node) => (
                                    <option key={node.id} value={node.id}>
                                      {node.title} ({node.id})
                                    </option>
                                  ))}
                              </NativeSelect>
                            </Field>
                            <div className="grid grid-cols-2 gap-2">
                              <Field label="Label">
                                <Input
                                  value={edge.label ?? ""}
                                  onChange={(event) =>
                                    updateEdge(edge.id, { label: event.target.value })
                                  }
                                  className="h-8 text-xs"
                                  placeholder="Optional"
                                />
                              </Field>
                              <Field label="Priority">
                                <Input
                                  type="number"
                                  value={edge.priority}
                                  onChange={(event) =>
                                    updateEdge(edge.id, {
                                      priority: Number(event.target.value) || 0,
                                    })
                                  }
                                  className="h-8 text-xs"
                                />
                              </Field>
                            </div>
                            <ConditionEditor
                              value={edge.condition ?? null}
                              onChange={(condition) =>
                                updateEdge(edge.id, { condition })
                              }
                              tools={tools}
                              allowed={["always", "caller_text", "tool_result"]}
                            />
                          </div>
                        ))}
                      </div>
                    </div>

                    <div className="flex gap-2 border-t border-border pt-3">
                      <Button
                        variant="secondary"
                        size="sm"
                        className="flex-1"
                        onClick={duplicateSelected}
                      >
                        Duplicate
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="text-danger hover:bg-danger-soft hover:text-danger"
                        onClick={deleteSelected}
                      >
                        Delete
                      </Button>
                    </div>
                  </>
                ) : (
                  <p className="text-[11px] text-muted-foreground">
                    Select a node on the canvas or add one to begin.
                  </p>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader className="pb-2">
                <div>
                  <CardTitle>Node library</CardTitle>
                  <CardDescription>Add a node to the current workflow.</CardDescription>
                </div>
              </CardHeader>
              <CardContent className="grid grid-cols-2 gap-2">
                {(Object.keys(kindStyles) as WorkflowNodeKind[]).map((kind) => {
                  const style = kindStyles[kind];
                  const Icon = style.icon;
                  return (
                    <button
                      key={kind}
                      type="button"
                      onClick={() => addNode(kind)}
                      disabled={!agentId}
                      className="flex items-center gap-2 rounded-lg border border-border bg-surface px-2 py-2 text-left text-[10px] font-medium transition hover:border-border-strong hover:bg-surface-subtle disabled:opacity-50"
                    >
                      <span className={cn("grid size-5 place-items-center rounded", style.iconBox)}>
                        <Icon className="size-3" />
                      </span>
                      {style.label}
                    </button>
                  );
                })}
              </CardContent>
            </Card>
          </div>
        </div>
      ) : null}
    </PageShell>
  );
}
