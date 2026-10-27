"use client";

import * as React from "react";
import Link from "next/link";
import {
  Bot,
  GitBranch,
  GripVertical,
  History,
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
import type { WorkflowNode, WorkflowNodeKind } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Textarea } from "@/components/ui/input";
import { workflowEdges as initialEdges, workflowNodes as initialNodes } from "@/lib/mock-data";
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

export function WorkflowView({ agentId }: { agentId?: string }) {
  const [nodes, setNodes] = React.useState(initialNodes);
  const [selectedId, setSelectedId] = React.useState("intent");
  const [saved, setSaved] = React.useState(true);
  const selected = nodes.find((node) => node.id === selectedId) ?? nodes[0];
  const nodeById = Object.fromEntries(nodes.map((node) => [node.id, node]));

  function updateConfig(key: string, value: string) {
    setNodes((current) =>
      current.map((node) =>
        node.id === selected.id
          ? { ...node, config: { ...node.config, [key]: value } }
          : node
      )
    );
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
              onClick={() => {
                setSaved(true);
                toast.success("Workflow saved", {
                  description: "Mock save · published version stays live until you deploy.",
                });
              }}
            >
              <Save className="size-3.5" /> {saved ? "Saved" : "Save changes"}
            </Button>
          </>
        }
      />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
        <Card className="overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
            <div className="flex items-center gap-1">
              <Button variant="ghost" size="icon-sm" aria-label="Undo">
                <Undo2 className="size-3.5" />
              </Button>
              <Button variant="ghost" size="icon-sm" aria-label="Redo">
                <Redo2 className="size-3.5" />
              </Button>
              <span className="mx-1 h-4 w-px bg-border" />
              <Button variant="ghost" size="icon-sm" aria-label="Zoom out">
                <Minus className="size-3.5" />
              </Button>
              <span className="w-10 text-center font-mono text-[10px] text-muted-foreground">
                100%
              </span>
              <Button variant="ghost" size="icon-sm" aria-label="Fit view">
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
                onClick={() => toast("Test call queued (mock)")}
              >
                <Play className="size-3" /> Test workflow
              </Button>
              <Button
                variant="secondary"
                size="xs"
                onClick={() => toast("Node picker lands in the workflow module")}
              >
                <Plus className="size-3" /> Add node
              </Button>
            </div>
          </div>
          <div className="dot-grid relative overflow-auto bg-[#fbfaf7]" style={{ maxHeight: 660 }}>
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
                    <path d="M 0 0 L 10 5 L 0 10 z" fill="#b9b8b1" />
                  </marker>
                </defs>
                {initialEdges.map((edge) => {
                  const source = nodeById[edge.from];
                  const target = nodeById[edge.to];
                  if (!source || !target) return null;
                  const path = edgePath(source, target);
                  return (
                    <g key={edge.id}>
                      <path
                        d={path.d}
                        fill="none"
                        stroke="#c9c8c2"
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
                const active = node.id === selected.id;
                return (
                  <button
                    key={node.id}
                    type="button"
                    onClick={() => setSelectedId(node.id)}
                    className={cn(
                      "absolute w-[200px] rounded-xl border bg-surface px-3 py-2.5 text-left shadow-[0_2px_6px_-2px_rgba(20,20,19,0.08)] transition hover:-translate-y-px hover:shadow-[0_8px_18px_-8px_rgba(20,20,19,0.2)]",
                      style.border,
                      active && "ring-2 ring-foreground/70 ring-offset-2 ring-offset-[#fbfaf7]"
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
            </div>
          </div>
        </Card>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle className="flex items-center gap-2">
                  <GripVertical className="size-3.5 text-subtle-foreground" />
                  {selected.title}
                </CardTitle>
                <CardDescription>{kindStyles[selected.kind].label} node</CardDescription>
              </div>
              <Badge variant="outline">{selected.id}</Badge>
            </CardHeader>
            <CardContent className="space-y-3">
              <Field label="Title">
                <Input
                  value={selected.title}
                  onChange={(event) => {
                    setNodes((current) =>
                      current.map((node) =>
                        node.id === selected.id ? { ...node, title: event.target.value } : node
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
                  onClick={() => toast("Node duplicated (mock)")}
                >
                  Duplicate
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-danger hover:bg-danger-soft hover:text-danger"
                  onClick={() => toast("Delete is disabled in the prototype")}
                >
                  Delete
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Node library</CardTitle>
                <CardDescription>Drag-to-add comes with the builder backend.</CardDescription>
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
                    onClick={() => toast(`${style.label} node added (mock)`)}
                    className="flex items-center gap-2 rounded-lg border border-border bg-surface px-2 py-2 text-left text-[10px] font-medium transition hover:border-border-strong hover:bg-surface-subtle"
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
    </PageShell>
  );
}
