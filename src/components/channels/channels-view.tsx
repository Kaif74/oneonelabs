"use client";

import * as React from "react";
import {
  ArrowUpRight,
  Check,
  Copy,
  Globe2,
  Hash,
  Loader2,
  Mail,
  MessageCircle,
  MessageSquare,
  Phone,
  Plus,
  Radio,
  RefreshCw,
  Send,
  Sparkles,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import type {
  Agent,
  ChannelDeployment,
  ChannelDeploymentKind,
  ChannelDeploymentStatus,
  ChannelStats,
} from "@/lib/types";
import {
  API_BASE,
  createChannel,
  getChannelStats,
  listChannels,
  updateChannel,
} from "@/lib/oneone-api";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

const channelMeta: Record<
  ChannelDeploymentKind,
  { icon: typeof Globe2; tone: string }
> = {
  web: { icon: Globe2, tone: "bg-blue-subtle text-blue-vivid" },
  phone: { icon: Phone, tone: "bg-green-subtle text-green-vivid" },
  whatsapp: { icon: MessageCircle, tone: "bg-green-subtle text-green-vivid" },
  sms: { icon: MessageSquare, tone: "bg-orange-subtle text-orange-vivid" },
  slack: { icon: Hash, tone: "bg-purple-subtle text-purple-vivid" },
  email: { icon: Mail, tone: "bg-gray-subtle text-gray-vivid" },
  telegram: { icon: Send, tone: "bg-cyan-subtle text-cyan-vivid" },
  teams: { icon: Users, tone: "bg-blue-subtle text-blue-vivid" },
};

const statusMeta: Record<
  ChannelDeploymentStatus,
  { label: string; variant: "success" | "warning" | "neutral" }
> = {
  live: { label: "Live", variant: "success" },
  setup: { label: "Setup needed", variant: "warning" },
  paused: { label: "Paused", variant: "neutral" },
};

function firstResponseLabel(ms: number): string {
  return ms > 0 ? `${(ms / 1000).toFixed(1)}s` : "—";
}

function dateLabel(iso: string | null): string {
  if (!iso) return "Not live";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Not live";
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function uptimeLabel(uptime: number): string {
  if (uptime <= 0) return "—";
  return uptime.toFixed(2).replace(/0$/, "");
}

function checklistFor(channel: ChannelDeployment): string[] {
  const raw = channel.config.checklist;
  if (Array.isArray(raw)) {
    return raw.filter((item): item is string => typeof item === "string");
  }
  return [];
}

export function ChannelsView({
  items,
  stats,
  agentItems,
}: {
  items: ChannelDeployment[];
  stats: ChannelStats;
  agentItems: Agent[];
}) {
  const [channels, setChannels] = React.useState(items);
  const [summary, setSummary] = React.useState(stats);
  const [selected, setSelected] = React.useState<ChannelDeployment | null>(null);
  const [addOpen, setAddOpen] = React.useState(false);
  const [snippet, setSnippet] = React.useState<"widget" | "embed" | "rest">("widget");
  const [copied, setCopied] = React.useState(false);
  const [refreshing, setRefreshing] = React.useState(false);

  const webChannel = channels.find((channel) => channel.kind === "web") ?? null;
  const apiOrigin = API_BASE.replace(/\/api\/v1\/?$/, "");
  const embedUrl = webChannel
    ? `${apiOrigin}/embed/channels/${encodeURIComponent(webChannel.id)}`
    : "";

  const snippets = {
    widget: webChannel
      ? `<script src="${apiOrigin}/widget.js" data-oneone-channel="${webChannel.id}" defer></script>`
      : "Add a web channel to generate your embed snippet.",
    embed: webChannel
      ? `<iframe
  src="${embedUrl}"
  title="${webChannel.name}"
  style="width:380px;height:600px;border:0"
></iframe>`
      : "Add a web channel to generate your embed URL.",
    rest: webChannel
      ? `curl -X POST "${API_BASE}/public/channels/${webChannel.id}/sessions" \\
  -H "Content-Type: application/json" \\
  -H "Origin: https://your-domain.com" \\
  -d '{"user_name":"Website visitor"}'`
      : "Add a web channel to generate an API example.",
  };

  const needsAttention = summary.setup + summary.paused;

  async function refresh() {
    if (refreshing) return;
    setRefreshing(true);
    try {
      const [nextChannels, nextStats] = await Promise.all([
        listChannels(),
        getChannelStats(),
      ]);
      setChannels(nextChannels);
      setSummary(nextStats);
      toast("Channel health refreshed", {
        description: `${nextStats.live} live · ${nextStats.total} configured`,
      });
    } catch (cause) {
      toast.error("Could not refresh channel health", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setRefreshing(false);
    }
  }

  async function copySnippet() {
    const text = snippets[snippet];
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard is unavailable in this browser");
      }
      await navigator.clipboard.writeText(text);
      setCopied(true);
      toast.success("Snippet copied");
      window.setTimeout(() => setCopied(false), 1600);
    } catch (cause) {
      toast.error("Could not copy the snippet", {
        description:
          cause instanceof Error ? cause.message : "Select the text and copy it manually.",
      });
    }
  }

  async function saveChannel(
    channel: ChannelDeployment,
    patch: Parameters<typeof updateChannel>[1]
  ): Promise<boolean> {
    try {
      const updated = await updateChannel(channel.id, patch);
      setChannels((current) =>
        current.map((item) => (item.id === updated.id ? updated : item))
      );
      setSummary(await getChannelStats());
      toast.success(`${updated.name} updated`);
      return true;
    } catch (cause) {
      toast.error("Channel could not be updated", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
      return false;
    }
  }

  async function addChannel(
    input: Parameters<typeof createChannel>[0]
  ): Promise<ChannelDeployment | null> {
    try {
      const created = await createChannel(input);
      setChannels((current) => [...current, created]);
      setSummary(await getChannelStats());
      return created;
    } catch (cause) {
      toast.error("Channel could not be added", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
      return null;
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Channels"
        description="Deploy the same agent across web, phone, messaging, and the tools your team already uses."
        actions={
          <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
            <Plus className="size-3.5" /> Add channel
          </Button>
        }
      />

      <div className="mb-5 grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          {
            label: "Live channels",
            value: summary.live,
            detail: `${summary.total} configured`,
          },
          {
            label: "Conversations · 24h",
            value: summary.conversations24h.toLocaleString(),
            detail: `${summary.paused} paused`,
          },
          {
            label: "Avg. first response",
            value: firstResponseLabel(summary.avgFirstResponseMs),
            detail: "weighted by channel traffic",
          },
          {
            label: "Needs attention",
            value: needsAttention,
            detail: summary.setup > 0 ? `${summary.setup} setup needed` : "setup or paused",
          },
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

      <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
        {channels.map((channel) => {
          const meta = channelMeta[channel.kind];
          const Icon = meta.icon;
          const status = statusMeta[channel.status];
          return (
            <Card key={channel.id} className="transition hover:border-border-strong">
              <CardContent className="p-4">
                <div className="flex items-start gap-3">
                  <span
                    className={cn(
                      "grid size-9 shrink-0 place-items-center rounded-lg",
                      meta.tone
                    )}
                  >
                    <Icon className="size-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <h3 className="truncate text-xs font-semibold">{channel.name}</h3>
                      <Badge variant={status.variant} dot>
                        {status.label}
                      </Badge>
                    </div>
                    <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                      {channel.description}
                    </p>
                  </div>
                </div>
                <div className="mt-3 grid grid-cols-3 gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
                  <div className="min-w-0">
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      Agent
                    </div>
                    <div className="mt-0.5 truncate text-[10px] font-medium">
                      {channel.agentName ?? "Unassigned"}
                    </div>
                  </div>
                  <div>
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      Convos
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] font-medium">
                      {channel.conversations24h.toLocaleString()}
                    </div>
                  </div>
                  <div>
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      First reply
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] font-medium">
                      {firstResponseLabel(channel.firstResponseMs)}
                    </div>
                  </div>
                </div>
                <div className="mt-3 flex items-center justify-between gap-2">
                  <span className="truncate text-[9px] text-subtle-foreground">
                    {channel.status === "live"
                      ? `Live since ${dateLabel(channel.liveSince)}`
                      : "Not receiving traffic"}
                  </span>
                  <Button
                    variant="ghost"
                    size="xs"
                    onClick={() => setSelected(channel)}
                  >
                    Configure <ArrowUpRight className="size-3" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          );
        })}

        {channels.length === 0 ? (
          <Card className="border-dashed bg-transparent lg:col-span-2 xl:col-span-2">
            <CardContent className="p-6 text-center text-xs text-muted-foreground">
              No channels configured yet. Add one to start routing traffic to an agent.
            </CardContent>
          </Card>
        ) : null}

        <Card className="border-dashed bg-transparent">
          <CardContent className="flex h-full flex-col justify-center p-5">
            <span className="grid size-9 place-items-center rounded-lg bg-surface-strong text-muted-foreground">
              <Sparkles className="size-4" />
            </span>
            <h3 className="mt-3 text-xs font-semibold">Email, Teams, and Telegram</h3>
            <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
              These adapters are not available yet. They stay in setup until a connector is
              configured, so no channel is shown as live without a working transport.
            </p>
            <Button variant="ghost" size="xs" className="mt-2 self-start px-0" asChild>
              <a href="/integrations">
                Explore integrations <ArrowUpRight className="size-3" />
              </a>
            </Button>
          </CardContent>
        </Card>
      </div>

      <div className="mt-6 grid gap-4 xl:grid-cols-[minmax(0,1fr)_360px]">
        <Card className="overflow-hidden">
          <CardHeader className="pb-3">
            <div>
              <CardTitle>Deploy in minutes</CardTitle>
              <CardDescription>Drop the widget in, or call the API from your backend.</CardDescription>
            </div>
            <Tabs
              value={snippet}
              onValueChange={(value) =>
                setSnippet(value as "widget" | "embed" | "rest")
              }
            >
              <TabsList>
                <TabsTrigger value="widget">Widget</TabsTrigger>
                <TabsTrigger value="embed">Iframe</TabsTrigger>
                <TabsTrigger value="rest">REST API</TabsTrigger>
              </TabsList>
            </Tabs>
          </CardHeader>
          <CardContent>
            <div className="relative overflow-hidden rounded-lg border border-border bg-foreground">
              <div className="flex items-center justify-between border-b border-background/10 px-3 py-2">
                <div className="flex items-center gap-1.5">
                  <span className="size-2 rounded-full bg-error" />
                  <span className="size-2 rounded-full bg-warning" />
                  <span className="size-2 rounded-full bg-success" />
                </div>
                <span className="font-mono text-[9px] text-background/40">oneone.dev</span>
                <button
                  type="button"
                  onClick={copySnippet}
                  className="flex items-center gap-1 text-[10px] text-background/50 transition hover:text-background"
                >
                  {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
                  {copied ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="overflow-x-auto px-4 py-4 font-mono text-[10px] leading-relaxed text-background/80">
                {snippets[snippet]}
              </pre>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-4 text-[10px] text-muted-foreground">
              <span className="flex items-center gap-1.5">
                <Check className="size-3 text-success" /> Real runtime sessions
              </span>
              <span className="flex items-center gap-1.5">
                <Check className="size-3 text-success" /> Guardrails and procedures
              </span>
              <span className="flex items-center gap-1.5">
                <Check className="size-3 text-success" /> Per-domain allowlist
              </span>
            </div>
            {webChannel ? (
              <div className="mt-3 flex flex-wrap items-center gap-3 text-[10px] text-muted-foreground">
                <span>
                  Channel ID <code className="font-mono">{webChannel.id}</code>
                </span>
                <a
                  className="inline-flex items-center gap-1 font-medium text-foreground hover:underline"
                  href={embedUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open embed preview <ArrowUpRight className="size-3" />
                </a>
              </div>
            ) : null}
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Channel health</CardTitle>
                <CardDescription>Last 24 hours</CardDescription>
              </div>
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={refresh}
                disabled={refreshing}
                aria-label="Refresh"
              >
                {refreshing ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="size-3.5" />
                )}
              </Button>
            </CardHeader>
            <CardContent className="space-y-3">
              {channels.map((channel) => {
                const meta = channelMeta[channel.kind];
                return (
                  <div key={channel.id} className="flex items-center gap-2.5">
                    <span
                      className={cn(
                        "grid size-6 place-items-center rounded",
                        meta.tone
                      )}
                    >
                      <meta.icon className="size-3" />
                    </span>
                    <span className="flex-1 truncate text-[11px]">{channel.name}</span>
                    <div className="h-1 w-20 overflow-hidden rounded-full bg-surface-strong">
                      <div
                        className={cn(
                          "h-full rounded-full",
                          channel.status === "live"
                            ? "bg-success"
                            : channel.status === "setup"
                              ? "bg-warning"
                              : "bg-muted-foreground/40"
                        )}
                        style={{
                          width:
                            channel.status === "setup"
                              ? "0%"
                              : `${Math.max(channel.uptime, 4)}%`,
                        }}
                      />
                    </div>
                    <span className="w-10 text-right font-mono text-[9px] text-subtle-foreground">
                      {uptimeLabel(channel.uptime)}
                    </span>
                  </div>
                );
              })}
              <div className="border-t border-border pt-3 text-[10px] leading-relaxed text-muted-foreground">
                Traffic is counted from real runtime sessions. Web and phone are the only
                live-capable transports today; other kinds remain in setup.
              </div>
            </CardContent>
          </Card>

          <div className="panel-tint rounded-xl border border-border p-4">
            <div className="flex items-center gap-1.5 text-xs font-medium">
              <Radio className="size-3.5 text-purple-vivid" /> One agent, every channel
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
              Agents keep their prompt, tools, and memory across channels. Channel adapters
              only change the transport and formatting.
            </p>
          </div>
        </div>
      </div>

      <ConfigureChannelDialog
        channel={selected}
        agents={agentItems}
        onOpenChange={(open) => !open && setSelected(null)}
        onSave={saveChannel}
      />

      <AddChannelDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        agents={agentItems}
        onCreate={addChannel}
      />
    </PageShell>
  );
}

const addable: Array<{
  kind: ChannelDeploymentKind;
  name: string;
  description: string;
  greeting: string;
}> = [
  {
    kind: "web",
    name: "Web widget",
    description: "Embed a real chat widget on your site.",
    greeting: "Hi! How can I help?",
  },
  {
    kind: "email",
    name: "Email",
    description: "Reply to inbound email with a grounded agent.",
    greeting: "Thanks for writing in. How can I help?",
  },
  {
    kind: "telegram",
    name: "Telegram",
    description: "Answer direct messages and group mentions.",
    greeting: "Hi! Ask me anything.",
  },
  {
    kind: "teams",
    name: "Microsoft Teams",
    description: "Deploy an internal agent for your team.",
    greeting: "Hi team — what can I help with?",
  },
];

function AddChannelDialog({
  open,
  onOpenChange,
  agents,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  agents: Agent[];
  onCreate: (input: Parameters<typeof createChannel>[0]) => Promise<ChannelDeployment | null>;
}) {
  const [kind, setKind] = React.useState<ChannelDeploymentKind>(addable[0].kind);
  const [agentId, setAgentId] = React.useState(agents[0]?.id ?? "");
  const [submitting, setSubmitting] = React.useState(false);
  const option = addable.find((item) => item.kind === kind) ?? addable[0];

  React.useEffect(() => {
    if (!open) return;
    setKind(addable[0].kind);
    setAgentId(agents[0]?.id ?? "");
    setSubmitting(false);
  }, [open, agents]);

  async function submit() {
    if (submitting) return;
    setSubmitting(true);
    const created = await onCreate({
      kind: option.kind,
      name: option.name,
      description: option.description,
      status: "setup",
      agentId: agentId || null,
      greeting: option.greeting,
      allowedDomains: [],
      config: {},
    });
    setSubmitting(false);
    if (!created) return;
    onOpenChange(false);
    toast.success(`${created.name} added`, {
      description:
        created.kind === "web"
          ? "Assign an agent, set allowed domains, then mark it live."
          : "It stays in setup until a connector is configured.",
    });
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a channel</DialogTitle>
          <DialogDescription>
            Every channel shares the same agent configuration and memory.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <div className="grid gap-2 sm:grid-cols-3">
            {addable.map((item) => {
              const meta = channelMeta[item.kind];
              return (
                <button
                  key={item.kind}
                  type="button"
                  onClick={() => setKind(item.kind)}
                  className={cn(
                    "rounded-lg border p-3 text-left transition",
                    kind === item.kind
                      ? "border-foreground/40 bg-surface-subtle shadow-[0_1px_2px_var(--color-shadow)]"
                      : "border-border hover:border-border-strong"
                  )}
                >
                  <span className={cn("grid size-7 place-items-center rounded-md", meta.tone)}>
                    <meta.icon className="size-3.5" />
                  </span>
                  <div className="mt-2 text-[11px] font-medium">{item.name}</div>
                  <div className="mt-0.5 text-[9px] leading-relaxed text-muted-foreground">
                    {item.description}
                  </div>
                </button>
              );
            })}
          </div>
          <Field label="Assigned agent">
            <Select value={agentId} onValueChange={setAgentId}>
              <SelectTrigger>
                <SelectValue placeholder="Select an agent" />
              </SelectTrigger>
              <SelectContent>
                {agents.map((agent) => (
                  <SelectItem key={agent.id} value={agent.id}>
                    {agent.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={submit}
            disabled={submitting || !agentId}
          >
            {submitting ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {submitting ? "Adding..." : "Add channel"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ConfigureChannelDialog({
  channel,
  agents,
  onOpenChange,
  onSave,
}: {
  channel: ChannelDeployment | null;
  agents: Agent[];
  onOpenChange: (open: boolean) => void;
  onSave: (
    channel: ChannelDeployment,
    patch: Parameters<typeof updateChannel>[1]
  ) => Promise<boolean>;
}) {
  const [agentId, setAgentId] = React.useState("");
  const [greeting, setGreeting] = React.useState("");
  const [status, setStatus] = React.useState<ChannelDeploymentStatus>("setup");
  const [domains, setDomains] = React.useState("");
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    if (!channel) return;
    setAgentId(channel.agentId ?? "");
    setGreeting(channel.greeting);
    setStatus(channel.status);
    setDomains(channel.allowedDomains.join(", "));
    setSaving(false);
  }, [channel]);

  async function submit() {
    if (!channel || saving) return;
    setSaving(true);
    const ok = await onSave(channel, {
      agentId: agentId || null,
      greeting,
      status,
      allowedDomains: domains
        .split(",")
        .map((domain) => domain.trim())
        .filter(Boolean),
    });
    setSaving(false);
    if (ok) onOpenChange(false);
  }

  const meta = channel ? channelMeta[channel.kind] : channelMeta.web;
  const Icon = meta.icon;

  return (
    <Dialog open={Boolean(channel)} onOpenChange={onOpenChange}>
      <DialogContent>
        {channel ? (
          <>
            <DialogHeader>
              <DialogTitle>
                <span className="flex items-center gap-2">
                  <Icon className="size-4" /> Configure {channel.name}
                </span>
              </DialogTitle>
              <DialogDescription>
                Choose which agent answers, then set how conversations start.
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-3">
              <Field label="Assigned agent">
                <Select value={agentId} onValueChange={setAgentId}>
                  <SelectTrigger>
                    <SelectValue placeholder="Unassigned" />
                  </SelectTrigger>
                  <SelectContent>
                    {agents.map((agent) => (
                      <SelectItem key={agent.id} value={agent.id}>
                        {agent.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Channel greeting">
                <Textarea
                  value={greeting}
                  onChange={(event) => setGreeting(event.target.value)}
                  className="min-h-20"
                  placeholder="How should the agent open the conversation?"
                />
              </Field>
              {channel.kind === "web" ? (
                <Field
                  label="Allowed domains"
                  description="Comma separated. Leave empty to allow any domain."
                >
                  <Input
                    value={domains}
                    onChange={(event) => setDomains(event.target.value)}
                    placeholder="oneone.dev, app.oneone.dev"
                  />
                </Field>
              ) : null}
              {channel.kind === "whatsapp" ? (
                <div className="space-y-2 rounded-lg border border-border bg-surface-subtle p-3">
                  <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
                    Setup checklist
                  </div>
                  {checklistFor(channel).map((item, index) => {
                    const complete = channel.status !== "setup" || index < 2;
                    return (
                      <div key={item} className="flex items-center gap-2 text-[11px]">
                        {complete ? (
                          <Check className="size-3 text-success" />
                        ) : (
                          <span className="size-3 rounded-full border border-border-strong" />
                        )}
                        <span className={complete ? "text-muted-foreground" : ""}>
                          {item}
                        </span>
                        {!complete ? (
                          <Badge variant="warning" className="ml-auto">
                            Review
                          </Badge>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : null}
              <Field
                label="Status"
                description={
                  channel.kind === "web" || channel.kind === "phone"
                    ? "Live channels accept real traffic. Assign an agent first."
                    : "This channel type has no connector yet, so it must stay in setup or paused."
                }
              >
                <Select
                  value={status}
                  onValueChange={(value) => setStatus(value as ChannelDeploymentStatus)}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem
                      value="live"
                      disabled={channel.kind !== "web" && channel.kind !== "phone"}
                    >
                      Live
                    </SelectItem>
                    <SelectItem value="paused">Paused</SelectItem>
                    <SelectItem value="setup">Setup needed</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
            </DialogBody>
            <DialogFooter>
              <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                size="sm"
                onClick={submit}
                disabled={saving}
              >
                {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
                {saving ? "Saving..." : "Save channel"}
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
