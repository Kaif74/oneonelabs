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
import type { WorkflowEdge, WorkflowNode, WorkflowNodeKind } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Textarea } from "@/components/ui/input";
import { getAgentWorkflow, updateAgentWorkflow } from "@/lib/oneone-api";
import { cn } from "@/lib/utils";

const NODE_WIDTH = 200;
const NODE_HEIGHT = 74;

const kindStyles: Record<
  WorkflowNodeKind,
  { icon: typeof Bot; label: string; iconBox: string; border: string }
> = {
  trigger: {
    icon: Play,
    label: "Trigger",
    iconBox: "bg-green-subtle text-green-vivid",
    border: "border-green-ring",
  },
  agent: {
    icon: Bot,
    label: "Agent",
    iconBox: "bg-gray-subtle text-gray-vivid",
    border: "border-border",
  },
  tool: {
    icon: Wrench,
    label: "Tool",
    iconBox: "bg-blue-subtle text-blue-vivid",
    border: "border-blue-ring",
  },
  logic: {
    icon: GitBranch,
    label: "Logic",
    iconBox: "bg-yellow-subtle text-yellow-vivid",
    border: "border-yellow-ring",
  },
  transfer: {
    icon: PhoneForwarded,
    label: "Transfer",
    iconBox: "bg-purple-subtle text-purple-vivid",
    border: "border-purple-ring",
  },
  end: {
    icon: Square,
    label: "End",
    iconBox: "bg-gray-subtle text-gray-vivid",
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

function nextNodePosition(nodes: WorkflowNode[]) {
  if (nodes.length === 0) return { x: 80, y: 60 };
  const maxY = Math.max(...nodes.map((node) => node.y));
  const sameRow = nodes.filter((node) => node.y === maxY);
  const maxX = Math.max(...sameRow.map((node) => node.x));
  if (maxX + NODE_WIDTH + 80 < 1200) {
    return { x: maxX + 80, y: maxY };
  }
  return { x: 80, y: maxY + 130 };
}

export function WorkflowView({ agentId }: { agentId?: string }) {
  const [nodes, setNodes] = React.useState<WorkflowNode[]>([]);
  const [edges, setEdges] = React.useState<WorkflowEdge[]>([]);
  const [selectedId, setSelectedId] = React.useState<string | null>(null);
  const [saved, setSaved] = React.useState(true);
  const [loading, setLoading] = React.useState(true);
  const [saving, setSaving] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  const refresh = React.useCallback(async () => {
    if (!agentId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const workflow = await getAgentWorkflow(agentId);
      setNodes(workflow.nodes);
      setEdges(workflow.edges);
      setSelectedId(workflow.nodes[0]?.id ?? null);
      setSaved(true);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load the workflow.");
    } finally {
      setLoading(false);
    }
  }, [agentId]);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const selected = nodes.find((node) => node.id === selectedId) ?? nodes[0] ?? null;
  const nodeById = Object.fromEntries(nodes.map((node) => [node.id, node]));

  function updateConfig(key: string, value: string) {
    if (!selected) return;
    setNodes((current) =>
      current.map((node) =>
        node.id === selected.id
          ? { ...node, config: { ...node.config, [key]: value } }
          : node
      )
    );
    setSaved(false);
  }

  async function save() {
    if (!agentId) return;
    setSaving(true);
    try {
      const workflow = await updateAgentWorkflow(agentId, nodes, edges);
      setNodes(workflow.nodes);
      setEdges(workflow.edges);
      setSaved(true);
      toast.success("Workflow saved");
    } catch (cause) {
      toast.error("Could not save the workflow", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  function addNode(kind: WorkflowNodeKind) {
    const style = kindStyles[kind];
    const position = nextNodePosition(nodes);
    const node: WorkflowNode = {
      id: `${kind}_${Math.random().toString(36).slice(2, 8)}`,
      kind,
      title: `New ${style.label.toLowerCase()}`,
      subtitle: "",
      x: position.x,
      y: position.y,
      config: {},
    };
    setNodes((current) => [...current, node]);
    setSelectedId(node.id);
    setSaved(false);
  }

  function duplicateSelected() {
    if (!selected) return;
    const node: WorkflowNode = {
      ...selected,
      id: `${selected.kind}_${Math.random().toString(36).slice(2, 8)}`,
      title: `${selected.title} copy`,
      x: selected.x + 40,
      y: selected.y + 40,
      config: { ...selected.config },
    };
    setNodes((current) => [...current, node]);
    setSelectedId(node.id);
    setSaved(false);
  }

  function deleteSelected() {
    if (!selected) return;
    setNodes((current) => current.filter((node) => node.id !== selected.id));
    setEdges((current) =>
      current.filter((edge) => edge.from !== selected.id && edge.to !== selected.id)
    );
    setSelectedId(nodes.find((node) => node.id !== selected.id)?.id ?? null);
    setSaved(false);
  }

  return (
    <PageShell>
      <PageHeader
        title="Workflow"
        description="Design deterministic call flows with branching, tools, and human handoffs."
        actions={
          <>
            <Button variant="secondary" size="sm" asChild>
              <Link href={agentId ? `/agents/${agentId}/versions` : "/agents"}>
                <History className="size-3.5" /> Version history
              </Link>
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => void save()}
              disabled={!agentId || saving || saved}
            >
              {saving ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              {saved ? "Saved" : "Save changes"}
            </Button>
          </>
        }
      />

      {error ? (
        <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <span>{error}</span>
          <Button variant="secondary" size="xs" onClick={() => void refresh()}>
            Retry
          </Button>
        </div>
      ) : null}

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Loading workflow...
        </div>
      ) : (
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
                <Button variant="ghost" size="icon-sm" aria-label="Zoom out" disabled>
                  <Minus className="size-3.5" />
                </Button>
                <span className="w-10 text-center font-mono text-[10px] text-muted-foreground">
                  100%
                </span>
                <Button variant="ghost" size="icon-sm" aria-label="Fit view" disabled>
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
            <div className="dot-grid relative overflow-auto bg-muted" style={{ maxHeight: 660 }}>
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
                <div className="relative" style={{ width: 1480, height: 660 }}>
                  <svg
                    className="pointer-events-none absolute inset-0"
                    width={1480}
                    height={660}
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
                        <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--color-border-emphasized)" />
                      </marker>
                    </defs>
                    {edges.map((edge) => {
                      const source = nodeById[edge.from];
                      const target = nodeById[edge.to];
                      if (!source || !target) return null;
                      const path = edgePath(source, target);
                      return (
                        <g key={edge.id}>
                          <path
                            d={path.d}
                            fill="none"
                            stroke="var(--color-border-emphasized)"
                            strokeWidth="1.5"
                            markerEnd="url(#workflow-arrow)"
                          />
                          {edge.label ? (
                            <g>
                              <rect
                                x={path.labelX - 22}
                                y={path.labelY - 8}
                                width="44"
                                height="16"
                                rx="4"
                                fill="var(--color-background-surface)"
                                stroke="var(--color-border)"
                              />
                              <text
                                x={path.labelX}
                                y={path.labelY + 3}
                                textAnchor="middle"
                                fontSize="9"
                                fill="var(--color-text-secondary)"
                              >
                                {edge.label}
                              </text>
                            </g>
                          ) : null}
                        </g>
                      );
                    })}
                  </svg>

                  {nodes.map((node) => {
                    const style = kindStyles[node.kind];
                    const Icon = style.icon;
                    const active = node.id === selected?.id;
                    return (
                      <button
                        key={node.id}
                        type="button"
                        onClick={() => setSelectedId(node.id)}
                        className={cn(
                          "absolute w-[200px] rounded-xl border bg-surface px-3 py-2.5 text-left shadow-[0_2px_6px_-2px_var(--color-shadow)] transition hover:-translate-y-px hover:shadow-[0_8px_18px_-8px_var(--color-shadow)]",
                          style.border,
                          active && "ring-2 ring-foreground/70 ring-offset-2 ring-offset-muted"
                        )}
                        style={{ left: node.x, top: node.y, height: NODE_HEIGHT }}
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
                        <span className="absolute -right-[5px] top-1/2 size-2.5 -translate-y-1/2 rounded-full border-2 border-surface bg-border-strong" />
                        {node.kind !== "trigger" ? (
                          <span className="absolute -left-[5px] top-1/2 size-2.5 -translate-y-1/2 rounded-full border-2 border-surface bg-border-strong" />
                        ) : null}
                      </button>
                    );
                  })}

                  <div className="absolute bottom-4 left-4 rounded-lg border border-border bg-surface/90 px-3 py-2 text-[9px] text-muted-foreground shadow-sm backdrop-blur">
                    <span className="font-medium text-foreground">Pipecat flow</span> · tool calls
                    stream inline with the conversation
                  </div>
                </div>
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
                        onChange={(event) => {
                          setNodes((current) =>
                            current.map((node) =>
                              node.id === selected.id
                                ? { ...node, title: event.target.value }
                                : node
                            )
                          );
                          setSaved(false);
                        }}
                        className="h-8 text-xs"
                      />
                    </Field>
                    <Field label="Subtitle">
                      <Input
                        value={selected.subtitle}
                        onChange={(event) => {
                          setNodes((current) =>
                            current.map((node) =>
                              node.id === selected.id
                                ? { ...node, subtitle: event.target.value }
                                : node
                            )
                          );
                          setSaved(false);
                        }}
                        className="h-8 text-xs"
                      />
                    </Field>
                    <div className="border-t border-border pt-3">
                      <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                        Configuration
                      </div>
                      <div className="space-y-2.5">
                        {Object.entries(selected.config).length === 0 ? (
                          <p className="text-[11px] text-muted-foreground">
                            No configuration values on this node.
                          </p>
                        ) : null}
                        {Object.entries(selected.config).map(([key, value]) => (
                          <Field key={key} label={key.replaceAll("_", " ")}>
                            {key === "message" || key === "intents" || key === "required" ? (
                              <Textarea
                                value={value}
                                onChange={(event) => updateConfig(key, event.target.value)}
                                className="min-h-14 text-[11px]"
                              />
                            ) : (
                              <Input
                                value={value}
                                onChange={(event) => updateConfig(key, event.target.value)}
                                className="h-8 text-xs"
                              />
                            )}
                          </Field>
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
      )}
    </PageShell>
  );
}
