"use client";

import * as React from "react";
import {
  ArrowUpRight,
  CalendarDays,
  Check,
  Clock,
  Download,
  Loader2,
  Megaphone,
  MoreHorizontal,
  Pause,
  PhoneCall,
  PhoneOutgoing,
  Play,
  Plus,
  ShieldCheck,
  Trash2,
  Upload,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import type {
  Agent,
  Campaign,
  CampaignCall,
  CampaignStats,
  DncEntry,
} from "@/lib/types";
import {
  createCampaign,
  createDncEntry,
  deleteDncEntry,
  dialCampaign,
  duplicateCampaign,
  getCampaignStats,
  listCampaignCalls,
  listDncEntries,
  pauseCampaign,
  resumeCampaign,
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
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

const statusMeta: Record<
  Campaign["status"],
  { label: string; variant: "success" | "warning" | "neutral" | "info" }
> = {
  running: { label: "Running", variant: "success" },
  paused: { label: "Paused", variant: "warning" },
  scheduled: { label: "Scheduled", variant: "info" },
  completed: { label: "Completed", variant: "neutral" },
  draft: { label: "Draft", variant: "warning" },
};

const dateFormatter = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});

function dateLabel(iso: string | null): string {
  if (!iso) return "Not scheduled";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Not scheduled";
  return dateFormatter.format(date);
}

function startLabel(campaign: Campaign): string {
  if (campaign.status === "draft") return "Draft · not scheduled";
  if (!campaign.startDate) return "Not scheduled";
  if (campaign.status === "scheduled") return `Starts ${dateLabel(campaign.startDate)}`;
  return `Started ${dateLabel(campaign.startDate)}`;
}

function hourLabel(hour: number): string {
  const suffix = hour >= 12 ? "PM" : "AM";
  const display = hour % 12 === 0 ? 12 : hour % 12;
  return `${display}:00 ${suffix}`;
}

function retryLabel(delays: number[]): string {
  if (!delays.length) return "—";
  const parts = delays.map((minutes) => {
    if (minutes < 60) return `${minutes}m`;
    if (minutes < 1440) return `${Math.round(minutes / 60)}h`;
    return `${Math.round(minutes / 1440)}d`;
  });
  return parts.join(" · ");
}

function durationLabel(seconds: number): string {
  if (seconds <= 0) return "—";
  const mins = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return mins > 0 ? `${mins}m ${rest}s` : `${rest}s`;
}

export function OutboundView({
  items,
  stats,
  agentItems,
}: {
  items: Campaign[];
  stats: CampaignStats;
  agentItems: Agent[];
}) {
  const [campaigns, setCampaigns] = React.useState(items);
  const [summary, setSummary] = React.useState(stats);
  const [tab, setTab] = React.useState("all");
  const [createOpen, setCreateOpen] = React.useState(false);
  const [reportCampaign, setReportCampaign] = React.useState<Campaign | null>(null);
  const [reportCalls, setReportCalls] = React.useState<CampaignCall[]>([]);
  const [reportLoading, setReportLoading] = React.useState(false);
  const [dncOpen, setDncOpen] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const filtered = campaigns.filter(
    (campaign) => tab === "all" || campaign.status === tab
  );
  const activeCampaign =
    campaigns.find((campaign) => campaign.status === "running") ??
    campaigns.find((campaign) => campaign.status === "scheduled") ??
    campaigns[0];
  const consented = campaigns.filter((campaign) => campaign.consentConfirmed).length;

  function replaceCampaign(updated: Campaign) {
    setCampaigns((current) =>
      current.map((item) => (item.id === updated.id ? updated : item))
    );
  }

  async function refreshStats() {
    setSummary(await getCampaignStats());
  }

  async function toggle(campaign: Campaign) {
    if (busyId) return;
    setBusyId(campaign.id);
    const updated =
      campaign.status === "running"
        ? await pauseCampaign(campaign.id)
        : await resumeCampaign(campaign.id);
    setBusyId(null);
    if (!updated) {
      toast.error("Campaign could not be updated", {
        description: "The API did not respond. Check that the backend is running.",
      });
      return;
    }
    replaceCampaign(updated);
    await refreshStats();
    toast.success(
      `${updated.name} ${updated.status === "running" ? "started" : "paused"}`
    );
  }

  async function dial(campaign: Campaign) {
    if (busyId) return;
    setBusyId(campaign.id);
    const result = await dialCampaign(campaign.id);
    setBusyId(null);
    if (!result) {
      toast.error("Dial could not be simulated", {
        description: "The API did not respond. Check that the backend is running.",
      });
      return;
    }
    replaceCampaign(result.campaign);
    await refreshStats();
    toast.success(`Dialed ${result.call.toNumber}`, {
      description: `${result.call.outcome} · ${durationLabel(result.call.durationSec)} · attempt ${result.campaign.completed} of ${result.campaign.contacts}`,
    });
  }

  async function duplicate(campaign: Campaign) {
    if (busyId) return;
    setBusyId(campaign.id);
    const copy = await duplicateCampaign(campaign.id);
    setBusyId(null);
    if (!copy) {
      toast.error("Campaign could not be duplicated", {
        description: "The API did not respond. Check that the backend is running.",
      });
      return;
    }
    setCampaigns((current) => [...current, copy]);
    await refreshStats();
    setTab("all");
    toast.success("Campaign duplicated", {
      description: `${copy.name} is a draft with a fresh audience.`,
    });
  }

  async function openReport(campaign: Campaign) {
    setReportCampaign(campaign);
    setReportCalls([]);
    setReportLoading(true);
    const calls = await listCampaignCalls(campaign.id, 20);
    setReportCalls(calls);
    setReportLoading(false);
  }

  async function addCampaign(input: Parameters<typeof createCampaign>[0]) {
    const created = await createCampaign(input);
    if (!created) return null;
    setCampaigns((current) => [created, ...current]);
    await refreshStats();
    return created;
  }

  return (
    <PageShell>
      <PageHeader
        title="Outbound"
        description="Launch compliant outbound calling campaigns with imported contacts, retries, and calling windows."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                const header = "name,phone,timezone\n";
                const blob = new Blob([header], { type: "text/csv" });
                const url = URL.createObjectURL(blob);
                const link = document.createElement("a");
                link.href = url;
                link.download = "oneone-contact-template.csv";
                link.click();
                URL.revokeObjectURL(url);
                toast.success("Contact template downloaded");
              }}
            >
              <Download className="size-3.5" /> Import template
            </Button>
            <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="size-3.5" /> New campaign
            </Button>
          </>
        }
      />

      <div className="mb-5 grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          {
            label: "Active campaigns",
            value: summary.active,
            detail: `${summary.scheduled} scheduled`,
          },
          {
            label: "Contacts reached",
            value: summary.reached.toLocaleString(),
            detail: `${summary.contacts.toLocaleString()} in audience`,
          },
          {
            label: "Avg. connect rate",
            value: `${summary.avgConnectRate.toFixed(1)}%`,
            detail: "across completed calls",
          },
          {
            label: "Meetings booked",
            value: summary.meetingsBooked,
            detail: `${summary.dncEntries} on do-not-call`,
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

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="min-w-0 max-w-full">
          <Tabs value={tab} onValueChange={setTab}>
            <TabsList className="grid h-auto w-full grid-cols-3 sm:inline-flex sm:h-8 sm:w-auto">
              {[
                ["all", "All"],
                ["running", "Running"],
                ["scheduled", "Scheduled"],
                ["paused", "Paused"],
                ["draft", "Drafts"],
                ["completed", "Completed"],
              ].map(([value, label]) => (
                <TabsTrigger
                  key={value}
                  value={value}
                  className="w-full sm:w-auto"
                >
                  {label}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        </div>
        <span className="ml-auto text-[10px] text-subtle-foreground">
          {filtered.length} campaigns
        </span>
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="space-y-3">
          {filtered.map((campaign) => {
            const meta = statusMeta[campaign.status];
            const progress =
              campaign.contacts === 0
                ? 0
                : Math.round((campaign.completed / campaign.contacts) * 100);
            const busy = busyId === campaign.id;
            return (
              <Card key={campaign.id} className="transition hover:border-border-strong">
                <CardContent className="p-4">
                  <div className="flex flex-wrap items-start gap-3">
                    <span
                      className={cn(
                        "grid size-9 shrink-0 place-items-center rounded-lg",
                        campaign.status === "running"
                          ? "bg-success-soft text-success"
                          : campaign.status === "scheduled"
                            ? "bg-info-soft text-info"
                            : campaign.status === "draft"
                              ? "bg-warning-soft text-warning"
                              : "bg-surface-strong text-muted-foreground"
                      )}
                    >
                      <Megaphone className="size-4" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-xs font-semibold">{campaign.name}</h3>
                        <Badge variant={meta.variant} dot>
                          {meta.label}
                        </Badge>
                      </div>
                      <div className="mt-0.5 text-[10px] text-muted-foreground">
                        {campaign.agentName ?? "Unassigned agent"} · {startLabel(campaign)}
                      </div>
                    </div>
                    <div className="flex w-full flex-wrap items-center justify-end gap-1 sm:w-auto sm:justify-start">
                      {campaign.status === "running" || campaign.status === "paused" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => toggle(campaign)}
                          disabled={busy}
                        >
                          {busy ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : campaign.status === "running" ? (
                            <Pause className="size-3" />
                          ) : (
                            <Play className="size-3" />
                          )}
                          {campaign.status === "running" ? "Pause" : "Resume"}
                        </Button>
                      ) : null}
                      {campaign.status === "running" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => dial(campaign)}
                          disabled={busy}
                        >
                          {busy ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : (
                            <PhoneOutgoing className="size-3" />
                          )}
                          Dial next
                        </Button>
                      ) : null}
                      {campaign.status === "draft" || campaign.status === "scheduled" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => toggle(campaign)}
                          disabled={busy}
                        >
                          {busy ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : (
                            <Play className="size-3" />
                          )}
                          Launch
                        </Button>
                      ) : null}
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <button
                            type="button"
                            className="grid size-7 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong hover:text-foreground"
                            aria-label="Campaign actions"
                          >
                            <MoreHorizontal className="size-4" />
                          </button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem onSelect={() => openReport(campaign)}>
                            <ArrowUpRight className="size-3.5" /> View report
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => duplicate(campaign)}>
                            <Plus className="size-3.5" /> Duplicate
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem onSelect={() => setDncOpen(true)}>
                            <ShieldCheck className="size-3.5" /> Do-not-call list
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                  </div>

                  <div className="mt-3 grid gap-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
                    <div>
                      <div className="mb-1.5 flex items-center justify-between text-[9px]">
                        <span className="text-subtle-foreground">
                          {campaign.completed.toLocaleString()} of{" "}
                          {campaign.contacts.toLocaleString()} contacted
                        </span>
                        <span className="font-mono text-muted-foreground">{progress}%</span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-surface-strong">
                        <div
                          className={cn(
                            "h-full rounded-full transition-all",
                            campaign.status === "completed" ? "bg-foreground/40" : "bg-success"
                          )}
                          style={{ width: `${progress}%` }}
                        />
                      </div>
                    </div>
                    <div className="flex gap-5 text-[10px]">
                      <div>
                        <div className="text-subtle-foreground">Connect</div>
                        <div className="mt-0.5 font-mono font-medium">
                          {campaign.connectRate > 0 ? `${campaign.connectRate}%` : "—"}
                        </div>
                      </div>
                      <div>
                        <div className="text-subtle-foreground">Meetings</div>
                        <div className="mt-0.5 font-mono font-medium">
                          {campaign.meetingsBooked}
                        </div>
                      </div>
                      <div>
                        <div className="text-subtle-foreground">Contacts</div>
                        <div className="mt-0.5 font-mono font-medium">{campaign.contacts}</div>
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
            );
          })}
          {filtered.length === 0 ? (
            <div className="rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
              <Megaphone className="mx-auto size-5 text-subtle-foreground" />
              <p className="mt-2 text-xs font-medium">No campaigns here</p>
              <p className="mt-1 text-[11px] text-muted-foreground">
                Create a campaign or switch tabs.
              </p>
            </div>
          ) : null}
        </div>

        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Calling window</CardTitle>
                <CardDescription>Local time, per contact.</CardDescription>
              </div>
              <Badge variant={activeCampaign?.consentConfirmed ? "success" : "warning"}>
                {activeCampaign?.consentConfirmed ? "On" : "Review"}
              </Badge>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="rounded-lg border border-border bg-surface-subtle p-3">
                <div className="flex items-center gap-1.5 text-[10px] font-medium">
                  <Clock className="size-3" />
                  {activeCampaign
                    ? `${hourLabel(activeCampaign.callingWindowStart)} – ${hourLabel(
                        activeCampaign.callingWindowEnd
                      )}`
                    : "9:00 AM – 5:00 PM"}
                </div>
                <div className="mt-2 flex gap-0.5">
                  {Array.from({ length: 24 }).map((_, hour) => (
                    <span
                      key={hour}
                      className={cn(
                        "h-5 flex-1 rounded-[2px]",
                        activeCampaign &&
                          hour >= activeCampaign.callingWindowStart &&
                          hour < activeCampaign.callingWindowEnd
                          ? "bg-[#b7e4c7]"
                          : "bg-surface-strong"
                      )}
                    />
                  ))}
                </div>
                <div className="mt-1 flex justify-between font-mono text-[8px] text-subtle-foreground">
                  <span>12a</span>
                  <span>6a</span>
                  <span>12p</span>
                  <span>6p</span>
                  <span>12a</span>
                </div>
              </div>
              <div className="flex items-start gap-2 text-[10px] leading-relaxed text-muted-foreground">
                <ShieldCheck className="mt-0.5 size-3.5 shrink-0 text-success" />
                Timezone-aware. Calls outside the window are queued for the next valid slot.
              </div>
              <div className="flex items-center justify-between border-t border-border pt-3 text-[10px]">
                <span className="text-muted-foreground">Max attempts per contact</span>
                <span className="font-mono font-medium">
                  {activeCampaign?.maxAttempts ?? 3}
                </span>
              </div>
              <div className="flex items-center justify-between text-[10px]">
                <span className="text-muted-foreground">Retry delay</span>
                <span className="font-mono font-medium">
                  {retryLabel(activeCampaign?.retryDelaysMinutes ?? [240, 1440, 4320])}
                </span>
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Compliance</CardTitle>
                <CardDescription>Suite-level guardrails.</CardDescription>
              </div>
              <ShieldCheck className="size-4 text-success" />
            </CardHeader>
            <CardContent className="space-y-2">
              {[
                `Do-not-call list synced · ${summary.dncEntries} entries`,
                `Consent captured · ${consented} of ${summary.total} campaigns`,
                "Recording disclosure at call start",
                "Opt-out handled automatically",
              ].map((item) => (
                <div
                  key={item}
                  className="flex items-center gap-2 text-[10px] text-muted-foreground"
                >
                  <Check className="size-3 text-success" /> {item}
                </div>
              ))}
              <Button
                variant="ghost"
                size="xs"
                className="mt-1 px-0"
                onClick={() => setDncOpen(true)}
              >
                Manage do-not-call list <ArrowUpRight className="size-3" />
              </Button>
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)] p-4">
            <div className="flex items-center gap-1.5 text-xs font-medium">
              <PhoneOutgoing className="size-3.5 text-[#6d3fc0]" /> Built on outbound SIP
            </div>
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
              Campaigns dial through your connected carrier. OneOne manages concurrency,
              answering-machine detection, and retries.
            </p>
          </div>
        </div>
      </div>

      <NewCampaignDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        agents={agentItems}
        onCreate={addCampaign}
      />

      <CampaignReportDialog
        campaign={reportCampaign}
        calls={reportCalls}
        loading={reportLoading}
        onOpenChange={(open) => {
          if (!open) setReportCampaign(null);
        }}
      />

      <DncDialog
        open={dncOpen}
        onOpenChange={setDncOpen}
        onChanged={refreshStats}
      />
    </PageShell>
  );
}

function NewCampaignDialog({
  open,
  onOpenChange,
  agents,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  agents: Agent[];
  onCreate: (input: Parameters<typeof createCampaign>[0]) => Promise<Campaign | null>;
}) {
  const [name, setName] = React.useState("");
  const [agentId, setAgentId] = React.useState("");
  const [contacts, setContacts] = React.useState("250");
  const [schedule, setSchedule] = React.useState("now");
  const [windowStart, setWindowStart] = React.useState("9");
  const [windowEnd, setWindowEnd] = React.useState("17");
  const [submitting, setSubmitting] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    setName("");
    setAgentId(agents[0]?.id ?? "");
    setContacts("250");
    setSchedule("now");
    setWindowStart("9");
    setWindowEnd("17");
    setSubmitting(false);
  }, [open, agents]);

  async function submit() {
    if (submitting || !name.trim() || !agentId) return;
    setSubmitting(true);
    const startDate =
      schedule === "tomorrow"
        ? new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString()
        : null;
    const created = await onCreate({
      name: name.trim(),
      agentId,
      status: schedule === "tomorrow" ? "scheduled" : "draft",
      contacts: Number(contacts) || 0,
      startDate,
      callingWindowStart: Number(windowStart),
      callingWindowEnd: Number(windowEnd),
      maxAttempts: 3,
      retryDelaysMinutes: [240, 1440, 4320],
      consentConfirmed: true,
    });
    setSubmitting(false);
    if (!created) {
      toast.error("Campaign could not be created", {
        description: "The API did not respond. Check that the backend is running.",
      });
      return;
    }
    onOpenChange(false);
    toast.success("Campaign created", {
      description:
        schedule === "tomorrow"
          ? "It is scheduled. Launch it when you are ready to dial."
          : "Review the audience, then launch when you're ready.",
    });
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New outbound campaign</DialogTitle>
          <DialogDescription>
            Pick an agent, import contacts, and choose when to start dialing.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Campaign name">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="November renewal reminders"
            />
          </Field>
          <Field label="Agent">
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
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Contacts">
              <Input
                value={contacts}
                onChange={(event) => setContacts(event.target.value.replace(/\D/g, ""))}
                inputMode="numeric"
              />
            </Field>
            <Field label="Start">
              <Select value={schedule} onValueChange={setSchedule}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="now">When launched</SelectItem>
                  <SelectItem value="tomorrow">Tomorrow, 9:00 AM</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Calling window opens">
              <Select
                value={windowStart}
                onValueChange={(value) => {
                  setWindowStart(value);
                  if (Number(windowEnd) <= Number(value)) {
                    setWindowEnd(String(Math.min(23, Number(value) + 1)));
                  }
                }}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Array.from({ length: 12 }, (_, index) => index + 8).map((hour) => (
                    <SelectItem key={hour} value={String(hour)}>
                      {hourLabel(hour)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field label="Calling window closes">
              <Select value={windowEnd} onValueChange={setWindowEnd}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Array.from({ length: 12 }, (_, index) => index + 12).map((hour) => (
                    <SelectItem
                      key={hour}
                      value={String(hour)}
                      disabled={hour <= Number(windowStart)}
                    >
                      {hourLabel(hour)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </div>
          <button
            type="button"
            onClick={() => toast("CSV picker is mocked in this build")}
            className="flex w-full items-center gap-3 rounded-lg border border-dashed border-border-strong bg-surface-subtle/60 px-4 py-4 text-left transition hover:border-foreground/30"
          >
            <span className="grid size-8 place-items-center rounded-lg bg-surface text-muted-foreground">
              <Upload className="size-4" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block text-[11px] font-medium">Upload a contact list</span>
              <span className="block text-[10px] text-muted-foreground">
                CSV with name, phone, and timezone. Deduped against the do-not-call list.
              </span>
            </span>
          </button>
          <div className="grid grid-cols-2 gap-2 rounded-lg border border-border bg-surface-subtle p-3 text-[10px]">
            <div className="flex items-center gap-1.5">
              <Users className="size-3 text-muted-foreground" /> {contacts || 0} contacts
            </div>
            <div className="flex items-center gap-1.5">
              <CalendarDays className="size-3 text-muted-foreground" />{" "}
              {schedule === "now" ? "Manual launch" : "Tomorrow"}
            </div>
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!name.trim() || !agentId || submitting}
            onClick={submit}
          >
            {submitting ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {submitting ? "Creating..." : "Create campaign"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function CampaignReportDialog({
  campaign,
  calls,
  loading,
  onOpenChange,
}: {
  campaign: Campaign | null;
  calls: CampaignCall[];
  loading: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={Boolean(campaign)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        {campaign ? (
          <>
            <DialogHeader>
              <DialogTitle>{campaign.name}</DialogTitle>
              <DialogDescription>
                {campaign.agentName ?? "Unassigned agent"} · {startLabel(campaign)}
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-border bg-border sm:grid-cols-4">
                {[
                  { label: "Contacted", value: campaign.completed.toLocaleString() },
                  { label: "Connected", value: campaign.connected.toLocaleString() },
                  { label: "Connect rate", value: `${campaign.connectRate}%` },
                  { label: "Meetings", value: campaign.meetingsBooked },
                ].map((stat) => (
                  <div key={stat.label} className="bg-surface px-3 py-2.5">
                    <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                      {stat.label}
                    </div>
                    <div className="mt-0.5 text-sm font-semibold">{stat.value}</div>
                  </div>
                ))}
              </div>

              <div className="rounded-lg border border-border">
                <div className="flex items-center justify-between border-b border-border px-3 py-2">
                  <span className="text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
                    Recent calls
                  </span>
                  <span className="text-[9px] text-subtle-foreground">
                    {calls.length} shown
                  </span>
                </div>
                <div className="max-h-72 overflow-y-auto">
                  {loading ? (
                    <div className="flex items-center gap-2 px-3 py-6 text-[11px] text-muted-foreground">
                      <Loader2 className="size-3.5 animate-spin" /> Loading calls...
                    </div>
                  ) : calls.length === 0 ? (
                    <div className="px-3 py-6 text-center text-[11px] text-muted-foreground">
                      No calls yet. Launch the campaign and dial the first contact.
                    </div>
                  ) : (
                    calls.map((call) => (
                      <div
                        key={call.id}
                        className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2.5 text-[10px] last:border-0"
                      >
                        <PhoneCall className="size-3.5 text-muted-foreground" />
                        <span className="font-mono font-medium">{call.toNumber}</span>
                        <span className="text-muted-foreground">{call.outcome}</span>
                        <span className="ml-auto flex items-center gap-2">
                          <span className="font-mono text-subtle-foreground">
                            {durationLabel(call.durationSec)}
                          </span>
                          <Badge
                            variant={
                              call.sentiment === "positive"
                                ? "success"
                                : call.sentiment === "negative"
                                  ? "danger"
                                  : "neutral"
                            }
                          >
                            {call.sentiment}
                          </Badge>
                        </span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </DialogBody>
            <DialogFooter>
              <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
                Close
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function DncDialog({
  open,
  onOpenChange,
  onChanged,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChanged: () => Promise<void>;
}) {
  const [entries, setEntries] = React.useState<DncEntry[]>([]);
  const [phone, setPhone] = React.useState("");
  const [reason, setReason] = React.useState("Requested removal");
  const [loading, setLoading] = React.useState(false);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    setLoading(true);
    setPhone("");
    setReason("Requested removal");
    listDncEntries().then((items) => {
      setEntries(items);
      setLoading(false);
    });
  }, [open]);

  async function add() {
    if (saving || !phone.trim()) return;
    setSaving(true);
    const entry = await createDncEntry({ phone: phone.trim(), reason });
    setSaving(false);
    if (!entry) {
      toast.error("Number could not be added to the DNC list");
      return;
    }
    setEntries((current) => [entry, ...current]);
    setPhone("");
    await onChanged();
    toast.success(`${entry.phone} added to the do-not-call list`);
  }

  async function remove(entry: DncEntry) {
    const ok = await deleteDncEntry(entry.id);
    if (!ok) {
      toast.error("Number could not be removed");
      return;
    }
    setEntries((current) => current.filter((item) => item.id !== entry.id));
    await onChanged();
    toast.success(`${entry.phone} removed from the do-not-call list`);
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Do-not-call list</DialogTitle>
          <DialogDescription>
            Numbers here are excluded from every campaign before dialing.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
            <div className="flex-1">
              <Field label="Phone number">
                <Input
                  value={phone}
                  onChange={(event) => setPhone(event.target.value)}
                  placeholder="+1 (415) 555-0100"
                />
              </Field>
            </div>
            <div className="flex-1">
              <Field label="Reason">
                <Input
                  value={reason}
                  onChange={(event) => setReason(event.target.value)}
                  placeholder="Requested removal"
                />
              </Field>
            </div>
            <Button
              variant="secondary"
              size="sm"
              onClick={add}
              disabled={saving || !phone.trim()}
            >
              {saving ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Plus className="size-3.5" />
              )}
              Add
            </Button>
          </div>
          <div className="max-h-72 overflow-y-auto rounded-lg border border-border">
            {loading ? (
              <div className="flex items-center gap-2 px-3 py-5 text-[11px] text-muted-foreground">
                <Loader2 className="size-3.5 animate-spin" /> Loading entries...
              </div>
            ) : entries.length === 0 ? (
              <div className="px-3 py-5 text-center text-[11px] text-muted-foreground">
                No numbers on the list.
              </div>
            ) : (
              entries.map((entry) => (
                <div
                  key={entry.id}
                  className="flex items-center gap-2 border-b border-border px-3 py-2.5 last:border-0"
                >
                  <div className="min-w-0 flex-1">
                    <div className="font-mono text-[11px] font-medium">{entry.phone}</div>
                    <div className="text-[9px] text-muted-foreground">
                      {entry.reason} · {entry.source}
                    </div>
                  </div>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={`Remove ${entry.phone}`}
                    onClick={() => remove(entry)}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              ))
            )}
          </div>
          <p className="text-[10px] leading-relaxed text-muted-foreground">
            Entries are deduped by number. Syncing with a regulatory list keeps existing manual
            opt-outs intact.
          </p>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
