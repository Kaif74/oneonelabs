"use client";

import * as React from "react";
import {
  ArrowUpRight,
  Check,
  Copy,
  Globe2,
  Hash,
  Mail,
  MessageCircle,
  MessageSquare,
  Phone,
  Plus,
  Radio,
  RefreshCw,
  Send,
  Settings2,
  Sparkles,
  Users,
} from "lucide-react";
import { toast } from "sonner";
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
import { agents } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

type ChannelStatus = "live" | "setup" | "paused";

interface ChannelConfig {
  id: string;
  name: string;
  description: string;
  icon: typeof Globe2;
  tone: string;
  status: ChannelStatus;
  agentId: string;
  conversations: number;
  firstResponse: string;
  liveSince: string;
}

const initialChannels: ChannelConfig[] = [
  {
    id: "web",
    name: "Web widget",
    description: "Embed an instant voice + chat agent on any page.",
    icon: Globe2,
    tone: "bg-[#eef3ff] text-[#2d5bb8]",
    status: "live",
    agentId: "support-triage-agent",
    conversations: 842,
    firstResponse: "0.9s",
    liveSince: "Aug 12",
  },
  {
    id: "phone",
    name: "Inbound phone",
    description: "Answer calls on your Twilio, Telnyx, or SIP numbers.",
    icon: Phone,
    tone: "bg-[#eef7ef] text-[#237a43]",
    status: "live",
    agentId: "hotel-reservation-agent",
    conversations: 316,
    firstResponse: "1.4s",
    liveSince: "Jun 03",
  },
  {
    id: "whatsapp",
    name: "WhatsApp",
    description: "Handle text and voice notes in the WhatsApp Business app.",
    icon: MessageCircle,
    tone: "bg-[#e8f8ee] text-[#1a7f45]",
    status: "setup",
    agentId: "support-triage-agent",
    conversations: 0,
    firstResponse: "—",
    liveSince: "Not live",
  },
  {
    id: "sms",
    name: "SMS",
    description: "Send reminders and confirmations, and accept replies.",
    icon: MessageSquare,
    tone: "bg-[#f9f1e6] text-[#9a5b17]",
    status: "paused",
    agentId: "appointment-reminder-agent",
    conversations: 54,
    firstResponse: "2.1s",
    liveSince: "Sep 28",
  },
  {
    id: "slack",
    name: "Slack",
    description: "Let teammates ask agents questions inside any channel.",
    icon: Hash,
    tone: "bg-[#f5eeff] text-[#6b3aa8]",
    status: "live",
    agentId: "support-triage-agent",
    conversations: 72,
    firstResponse: "0.6s",
    liveSince: "Oct 02",
  },
];

const statusMeta: Record<
  ChannelStatus,
  { label: string; variant: "success" | "warning" | "neutral" }
> = {
  live: { label: "Live", variant: "success" },
  setup: { label: "Setup needed", variant: "warning" },
  paused: { label: "Paused", variant: "neutral" },
};

const snippets = {
  widget: `<script src="https://cdn.oneone.dev/widget.js" defer></script>
<script>
  OneOne.init({
    agentId: "support-triage-agent",
    position: "bottom-right",
    theme: "light",
  });
</script>`,
  sdk: `import { OneOne } from "@oneone/server";

const oneone = new OneOne({ apiKey: process.env.ONEONE_KEY });

const call = await oneone.calls.create({
  agentId: "support-triage-agent",
  channel: "web",
  metadata: { plan: "enterprise" },
});`,
  webhook: `curl https://api.oneone.dev/v1/webhooks \\
  -H "Authorization: Bearer $ONEONE_KEY" \\
  -d '{
    "url": "https://acme.com/hooks/oneone",
    "events": ["conversation.ended", "tool.failed"]
  }'`,
};

export function ChannelsView() {
  const [channels, setChannels] = React.useState(initialChannels);
  const [selected, setSelected] = React.useState<ChannelConfig | null>(null);
  const [addOpen, setAddOpen] = React.useState(false);
  const [snippet, setSnippet] = React.useState<keyof typeof snippets>("widget");
  const [copied, setCopied] = React.useState(false);

  const live = channels.filter((channel) => channel.status === "live").length;
  const totalConversations = channels.reduce((sum, channel) => sum + channel.conversations, 0);

  function copySnippet() {
    if (navigator.clipboard) navigator.clipboard.writeText(snippets[snippet]);
    setCopied(true);
    toast.success("Snippet copied");
    window.setTimeout(() => setCopied(false), 1600);
  }

  return (
    <PageShell>
      <PageHeader
        title="Channels"
        description="Deploy the same agent across web, phone, messaging, and the tools your team already uses."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => toast("Routing rules are mocked in this build")}
            >
              <Settings2 className="size-3.5" /> Routing rules
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => setAddOpen(true)}
            >
              <Plus className="size-3.5" /> Add channel
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Live channels", value: live, detail: `${channels.length} configured` },
          { label: "Conversations · 24h", value: totalConversations.toLocaleString(), detail: "+12.8% vs. yesterday" },
          { label: "Avg. first response", value: "1.1s", detail: "across all channels" },
          { label: "Needs attention", value: channels.filter((channel) => channel.status !== "live").length, detail: "setup or paused" },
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
          const Icon = channel.icon;
          const meta = statusMeta[channel.status];
          const activeAgent = agents.find((agent) => agent.id === channel.agentId);
          return (
            <Card key={channel.id} className="transition hover:border-border-strong">
              <CardContent className="p-4">
                <div className="flex items-start gap-3">
                  <span className={cn("grid size-9 shrink-0 place-items-center rounded-lg", channel.tone)}>
                    <Icon className="size-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <h3 className="text-xs font-semibold">{channel.name}</h3>
                      <Badge variant={meta.variant} dot>
                        {meta.label}
                      </Badge>
                    </div>
                    <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                      {channel.description}
                    </p>
                  </div>
                </div>
                <div className="mt-3 grid grid-cols-3 gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
                  <div>
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      Agent
                    </div>
                    <div className="mt-0.5 truncate text-[10px] font-medium">
                      {activeAgent?.name ?? "Unassigned"}
                    </div>
                  </div>
                  <div>
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      Convos
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] font-medium">
                      {channel.conversations.toLocaleString()}
                    </div>
                  </div>
                  <div>
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      First reply
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] font-medium">
                      {channel.firstResponse}
                    </div>
                  </div>
                </div>
                <div className="mt-3 flex items-center justify-between">
                  <span className="text-[9px] text-subtle-foreground">
                    {channel.status === "live" ? `Live since ${channel.liveSince}` : "Not receiving traffic"}
                  </span>
                  <Button variant="ghost" size="xs" onClick={() => setSelected(channel)}>
                    Configure <ArrowUpRight className="size-3" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          );
        })}

        <Card className="border-dashed bg-transparent">
          <CardContent className="flex h-full flex-col justify-center p-5">
            <span className="grid size-9 place-items-center rounded-lg bg-surface-strong text-muted-foreground">
              <Sparkles className="size-4" />
            </span>
            <h3 className="mt-3 text-xs font-semibold">Email, Teams, and more</h3>
            <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
              New channels ship as adapters over the same Pipecat transport. Request one or
              build it with the channel SDK.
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
            <Tabs value={snippet} onValueChange={(value) => setSnippet(value as keyof typeof snippets)}>
              <TabsList>
                <TabsTrigger value="widget">Widget</TabsTrigger>
                <TabsTrigger value="sdk">Server SDK</TabsTrigger>
                <TabsTrigger value="webhook">Webhooks</TabsTrigger>
              </TabsList>
            </Tabs>
          </CardHeader>
          <CardContent>
            <div className="relative overflow-hidden rounded-lg border border-border bg-[#1b1b19]">
              <div className="flex items-center justify-between border-b border-white/10 px-3 py-2">
                <div className="flex items-center gap-1.5">
                  <span className="size-2 rounded-full bg-[#ff5f57]" />
                  <span className="size-2 rounded-full bg-[#febc2e]" />
                  <span className="size-2 rounded-full bg-[#28c840]" />
                </div>
                <span className="font-mono text-[9px] text-white/40">oneone.dev</span>
                <button
                  type="button"
                  onClick={copySnippet}
                  className="flex items-center gap-1 text-[10px] text-white/50 transition hover:text-white"
                >
                  {copied ? <Check className="size-3" /> : <Copy className="size-3" />}
                  {copied ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="overflow-x-auto px-4 py-4 font-mono text-[10px] leading-relaxed text-[#d8d6cf]">
                {snippets[snippet]}
              </pre>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-4 text-[10px] text-muted-foreground">
              <span className="flex items-center gap-1.5">
                <Check className="size-3 text-success" /> WebRTC + WebSocket transport
              </span>
              <span className="flex items-center gap-1.5">
                <Check className="size-3 text-success" /> Server-side tools
              </span>
              <span className="flex items-center gap-1.5">
                <Check className="size-3 text-success" /> Signed event webhooks
              </span>
            </div>
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Channel health</CardTitle>
                <CardDescription>Last 24 hours</CardDescription>
              </div>
              <Button variant="ghost" size="icon-sm" onClick={() => toast("Health refreshed")} aria-label="Refresh">
                <RefreshCw className="size-3.5" />
              </Button>
            </CardHeader>
            <CardContent className="space-y-3">
              {channels.map((channel) => (
                <div key={channel.id} className="flex items-center gap-2.5">
                  <span className={cn("grid size-6 place-items-center rounded", channel.tone)}>
                    <channel.icon className="size-3" />
                  </span>
                  <span className="flex-1 text-[11px]">{channel.name}</span>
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
                          channel.status === "live"
                            ? "92%"
                            : channel.status === "setup"
                              ? "35%"
                              : "10%",
                      }}
                    />
                  </div>
                  <span className="w-8 text-right font-mono text-[9px] text-subtle-foreground">
                    {channel.status === "live" ? "99.9" : channel.status === "setup" ? "—" : "—"}
                  </span>
                </div>
              ))}
              <div className="border-t border-border pt-3 text-[10px] leading-relaxed text-muted-foreground">
                Uptime is measured per channel edge. Failures fall back to the next channel in
                your routing rules.
              </div>
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)] p-4">
            <div className="flex items-center gap-1.5 text-xs font-medium">
              <Radio className="size-3.5 text-[#6d3fc0]" /> One agent, every channel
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
        onOpenChange={(open) => !open && setSelected(null)}
        onSave={(updated) => {
          setChannels((current) =>
            current.map((channel) => (channel.id === updated.id ? updated : channel))
          );
          setSelected(null);
          toast.success(`${updated.name} updated`);
        }}
      />

      <AddChannelDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        onCreate={(channel) => {
          setChannels((current) => [...current, channel]);
          setAddOpen(false);
          toast.success(`${channel.name} added`, {
            description: "Finish setup, then route a number or domain to it.",
          });
        }}
      />
    </PageShell>
  );
}

function AddChannelDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (channel: ChannelConfig) => void;
}) {
  const addable = [
    {
      id: "email",
      name: "Email",
      description: "Reply to inbound email with a grounded agent.",
      icon: Mail,
      tone: "bg-[#f2f2ef] text-[#52525b]",
    },
    {
      id: "telegram",
      name: "Telegram",
      description: "Answer direct messages and group mentions.",
      icon: Send,
      tone: "bg-[#eef7fb] text-[#1f7a9e]",
    },
    {
      id: "teams",
      name: "Microsoft Teams",
      description: "Deploy an internal agent for your team.",
      icon: Users,
      tone: "bg-[#f0f3ff] text-[#4353b8]",
    },
  ];
  const [kind, setKind] = React.useState(addable[0].id);
  const [agentId, setAgentId] = React.useState(agents[0]?.id ?? "");
  const option = addable.find((item) => item.id === kind) ?? addable[0];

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
            {addable.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setKind(item.id)}
                className={cn(
                  "rounded-lg border p-3 text-left transition",
                  kind === item.id
                    ? "border-foreground/40 bg-surface-subtle shadow-[0_1px_2px_rgba(20,20,19,0.06)]"
                    : "border-border hover:border-border-strong"
                )}
              >
                <span className={cn("grid size-7 place-items-center rounded-md", item.tone)}>
                  <item.icon className="size-3.5" />
                </span>
                <div className="mt-2 text-[11px] font-medium">{item.name}</div>
                <div className="mt-0.5 text-[9px] leading-relaxed text-muted-foreground">
                  {item.description}
                </div>
              </button>
            ))}
          </div>
          <Field label="Assigned agent">
            <Select value={agentId} onValueChange={setAgentId}>
              <SelectTrigger>
                <SelectValue />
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
            onClick={() =>
              onCreate({
                id: `${option.id}-${Date.now()}`,
                name: option.name,
                description: option.description,
                icon: option.icon,
                tone: option.tone,
                status: "setup",
                agentId,
                conversations: 0,
                firstResponse: "—",
                liveSince: "Not live",
              })
            }
          >
            Add channel
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ConfigureChannelDialog({
  channel,
  onOpenChange,
  onSave,
}: {
  channel: ChannelConfig | null;
  onOpenChange: (open: boolean) => void;
  onSave: (channel: ChannelConfig) => void;
}) {
  const [draft, setDraft] = React.useState<ChannelConfig | null>(channel);

  React.useEffect(() => setDraft(channel), [channel]);

  return (
    <Dialog open={Boolean(channel)} onOpenChange={onOpenChange}>
      <DialogContent>
        {draft ? (
          <>
            <DialogHeader>
              <DialogTitle>
                <span className="flex items-center gap-2">
                  <draft.icon className="size-4" /> Configure {draft.name}
                </span>
              </DialogTitle>
              <DialogDescription>
                Choose which agent answers, then set how conversations start.
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-3">
              <Field label="Assigned agent">
                <Select
                  value={draft.agentId}
                  onValueChange={(value) => setDraft({ ...draft, agentId: value })}
                >
                  <SelectTrigger>
                    <SelectValue />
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
                  defaultValue="Hi! I can help with bookings, changes, and questions. What do you need today?"
                  className="min-h-20"
                />
              </Field>
              {draft.id === "web" ? (
                <Field label="Allowed domains">
                  <Input defaultValue="oneone.dev, app.oneone.dev" />
                </Field>
              ) : null}
              {draft.id === "whatsapp" ? (
                <div className="space-y-2 rounded-lg border border-border bg-surface-subtle p-3">
                  <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
                    Setup checklist
                  </div>
                  {[
                    "Meta Business account connected",
                    "Phone number verified",
                    "Message template approved",
                  ].map((item, index) => (
                    <div key={item} className="flex items-center gap-2 text-[11px]">
                      {index < 2 ? (
                        <Check className="size-3 text-success" />
                      ) : (
                        <span className="size-3 rounded-full border border-border-strong" />
                      )}
                      <span className={index < 2 ? "text-muted-foreground" : ""}>{item}</span>
                      {index === 1 ? (
                        <Badge variant="warning" className="ml-auto">
                          Review
                        </Badge>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : null}
              <Field label="Status">
                <Select
                  value={draft.status}
                  onValueChange={(value) =>
                    setDraft({ ...draft, status: value as ChannelStatus })
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="live">Live</SelectItem>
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
              <Button variant="primary" size="sm" onClick={() => onSave(draft)}>
                Save channel
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
