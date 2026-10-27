"use client";

import * as React from "react";
import {
  Code2,
  Copy,
  MoreHorizontal,
  Play,
  Plus,
  Search,
  Sparkles,
  Trash2,
  Webhook,
  Wrench,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import type { Tool } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { tools as allTools } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const methodStyles: Record<string, string> = {
  GET: "bg-[#eef3ff] text-[#2d5bb8]",
  POST: "bg-[#eef7ef] text-[#237a43]",
  PUT: "bg-[#fdf6e9] text-[#8a6114]",
  PATCH: "bg-[#f4eeff] text-[#6d3fc0]",
  DELETE: "bg-[#fdf0ef] text-[#b23b34]",
  "-": "bg-surface-strong text-muted-foreground",
};

export function ToolsView({
  agentId,
  items = allTools,
}: {
  agentId?: string;
  items?: Tool[];
}) {
  const [tools, setTools] = React.useState(items);
  const [query, setQuery] = React.useState("");
  const [tab, setTab] = React.useState("all");
  const [addOpen, setAddOpen] = React.useState(false);

  const filtered = tools.filter((tool) => {
    const matchesTab =
      tab === "all" || (tab === "webhook" ? tool.kind === "webhook" : tool.kind === "system");
    const matchesQuery = `${tool.name} ${tool.description}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  const webhookCount = tools.filter((tool) => tool.kind === "webhook").length;
  const callCount = tools.reduce((sum, tool) => sum + tool.usage, 0);

  function addTool(tool: Tool) {
    setTools((current) => [tool, ...current]);
    toast.success(`${tool.name} created`);
  }

  return (
    <PageShell>
      <PageHeader
        title="Tools"
        description="Give the agent actions: fetch data, write records, transfer calls, or trigger automations."
        actions={
          <>
            <Button variant="secondary" size="sm" asChild>
              <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
                <Code2 className="size-3.5" /> Function calling guide
              </a>
            </Button>
            <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
              <Plus className="size-3.5" /> Add tool
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Total tools", value: tools.length, detail: "webhooks + built-ins" },
          { label: "Webhooks", value: webhookCount, detail: "connected endpoints" },
          { label: "Tool calls", value: callCount, detail: "last 7 days" },
          { label: "Error rate", value: "0.8%", detail: "1 failure in 128 calls" },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">{stat.value}</div>
            <div className="mt-0.5 text-[10px] text-muted-foreground">{stat.detail}</div>
          </div>
        ))}
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="all">All</TabsTrigger>
            <TabsTrigger value="webhook">Webhooks</TabsTrigger>
            <TabsTrigger value="system">Built-in</TabsTrigger>
          </TabsList>
        </Tabs>
        <div className="relative ml-auto min-w-[200px] max-w-[280px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search tools..."
            className="h-8 pl-8 text-xs"
          />
        </div>
      </div>

      <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
        {filtered.map((tool) => (
          <Card key={tool.id} className="group flex flex-col transition hover:border-border-strong">
            <CardHeader className="pb-2">
              <div className="flex min-w-0 items-start gap-2.5">
                <span
                  className={cn(
                    "mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg text-[9px] font-semibold",
                    tool.kind === "system"
                      ? "bg-[#f5f4f0] text-[#5f5f59]"
                      : methodStyles[tool.method]
                  )}
                >
                  {tool.kind === "system" ? <Zap className="size-4" /> : tool.method}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <CardTitle className="truncate font-mono text-xs">{tool.name}</CardTitle>
                    {tool.kind === "system" ? (
                      <Badge variant="outline">Built-in</Badge>
                    ) : (
                      <span className="size-1.5 shrink-0 rounded-full bg-success" />
                    )}
                  </div>
                  <CardDescription className="mt-1 line-clamp-2">
                    {tool.description}
                  </CardDescription>
                </div>
              </div>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button
                    type="button"
                    className="grid size-7 shrink-0 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong hover:text-foreground"
                    aria-label="Tool actions"
                  >
                    <MoreHorizontal className="size-4" />
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => toast.success("Test run passed (mock)")}>
                    <Play className="size-3.5" /> Test tool
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    onSelect={() => {
                      if (navigator.clipboard) navigator.clipboard.writeText(tool.endpoint);
                      toast.success("Endpoint copied");
                    }}
                  >
                    <Copy className="size-3.5" /> Copy endpoint
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    destructive
                    onSelect={() => {
                      setTools((current) => current.filter((item) => item.id !== tool.id));
                      toast("Tool removed");
                    }}
                  >
                    <Trash2 className="size-3.5" /> Remove
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </CardHeader>
            <div className="px-5 pb-4">
              <div className="rounded-md border border-border bg-surface-subtle px-2 py-1.5 font-mono text-[9px] text-muted-foreground">
                <span className="mr-1 text-subtle-foreground">URL</span>
                <span className="break-all">{tool.endpoint}</span>
              </div>
              {tool.schema ? (
                <div className="mt-2 flex items-center gap-1.5 text-[9px] text-subtle-foreground">
                  <Code2 className="size-3" /> JSON schema attached
                </div>
              ) : null}
            </div>
            <div className="mt-auto flex items-center justify-between border-t border-border px-5 py-2.5">
              <span className="text-[10px] text-subtle-foreground">
                <span className="font-medium text-foreground">{tool.usage}</span> calls · 7d
              </span>
              <div className="flex items-center gap-1">
                <Badge variant={tool.status === "ready" ? "success" : "danger"} dot>
                  {tool.status === "ready" ? "Ready" : "Error"}
                </Badge>
              </div>
            </div>
          </Card>
        ))}
        {filtered.length === 0 ? (
          <div className="col-span-full rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
            <Wrench className="mx-auto size-5 text-border-strong" />
            <p className="mt-2 text-xs font-medium">No tools found</p>
            <p className="mt-1 text-[11px] text-muted-foreground">
              Try a different search or add a webhook.
            </p>
          </div>
        ) : null}
      </div>

      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-[linear-gradient(110deg,#fcfbf7,#f7f4ff)] px-4 py-3">
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <Sparkles className="size-3.5 text-[#6d4aff]" />
          Pipecat executes tool calls inline with the conversation. Every call is logged with
          arguments, latency, and the final result.
        </div>
        <Button variant="secondary" size="sm" onClick={() => setAddOpen(true)}>
          <Webhook className="size-3.5" /> Add a webhook
        </Button>
      </div>

      <AddToolDialog open={addOpen} onOpenChange={setAddOpen} onCreate={addTool} />
    </PageShell>
  );
}

function AddToolDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (tool: Tool) => void;
}) {
  const [name, setName] = React.useState("get_order_status");
  const [description, setDescription] = React.useState("Look up the status of an order.");
  const [method, setMethod] = React.useState<Tool["method"]>("GET");
  const [url, setUrl] = React.useState("https://api.example.com/orders/status");
  const [schema, setSchema] = React.useState(
    '{\n  "type": "object",\n  "properties": {\n    "order_id": { "type": "string" }\n  },\n  "required": ["order_id"]\n}'
  );

  function create() {
    onCreate({
      id: `tool_${Date.now()}`,
      name,
      kind: "webhook",
      method,
      endpoint: url,
      description,
      usage: 0,
      status: "ready",
      schema,
    });
    onOpenChange(false);
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>Add a webhook tool</DialogTitle>
          <DialogDescription>
            Describe the action and provide a JSON schema. The model decides when to call it.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="grid gap-4 sm:grid-cols-2">
          <Field label="Tool name" description="Use snake_case. The model sees this name.">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              className="font-mono text-xs"
            />
          </Field>
          <Field label="Method">
            <Select value={method} onValueChange={(value) => setMethod(value as Tool["method"])}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="GET">GET</SelectItem>
                <SelectItem value="POST">POST</SelectItem>
                <SelectItem value="PUT">PUT</SelectItem>
                <SelectItem value="PATCH">PATCH</SelectItem>
                <SelectItem value="DELETE">DELETE</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Description" className="sm:col-span-2">
            <Textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className="min-h-16"
            />
          </Field>
          <Field label="Endpoint URL" className="sm:col-span-2">
            <Input
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              className="font-mono text-xs"
            />
          </Field>
          <Field
            label="Parameters schema"
            hint="JSON Schema"
            description="The model uses this to build valid arguments."
            className="sm:col-span-2"
          >
            <Textarea
              value={schema}
              onChange={(event) => setSchema(event.target.value)}
              className="min-h-36 font-mono text-[10px]"
            />
          </Field>
          <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2.5 sm:col-span-2">
            <div className="flex items-center gap-1.5 text-[10px] font-medium">
              <Zap className="size-3" /> Auth
            </div>
            <p className="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">
              Static headers and workspace secrets can be attached after creation. Secrets are
              encrypted at rest in the backend module.
            </p>
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="primary" size="sm" onClick={create} disabled={!name.trim()}>
            Create tool
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
