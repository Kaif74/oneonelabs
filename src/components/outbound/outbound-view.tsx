"use client";

import * as React from "react";
import {
  ArrowUpRight,
  CalendarDays,
  Check,
  Clock,
  Download,
  Megaphone,
  MoreHorizontal,
  Pause,
  PhoneCall,
  PhoneOutgoing,
  Play,
  Plus,
  ShieldCheck,
  Upload,
  Users,
} from "lucide-react";
import { toast } from "sonner";
import type { Campaign } from "@/lib/types";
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
import { agents, campaigns as initialCampaigns } from "@/lib/mock-data";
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

export function OutboundView() {
  const [campaigns, setCampaigns] = React.useState(initialCampaigns);
  const [tab, setTab] = React.useState("all");
  const [createOpen, setCreateOpen] = React.useState(false);

  const filtered = campaigns.filter(
    (campaign) => tab === "all" || campaign.status === tab
  );
  const running = campaigns.filter((campaign) => campaign.status === "running").length;
  const reached = campaigns.reduce((sum, campaign) => sum + campaign.completed, 0);
  const connectRate =
    campaigns.filter((campaign) => campaign.connectRate > 0).reduce((sum, campaign) => sum + campaign.connectRate, 0) /
    Math.max(1, campaigns.filter((campaign) => campaign.connectRate > 0).length);

  function toggle(campaign: Campaign) {
    const next = campaign.status === "running" ? "paused" : "running";
    setCampaigns((current) =>
      current.map((item) =>
        item.id === campaign.id
          ? { ...item, status: next }
          : item
      )
    );
    toast.success(`${campaign.name} ${next === "running" ? "resumed" : "paused"}`);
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
              onClick={() => toast("Contact list template downloaded (mock)")}
            >
              <Download className="size-3.5" /> Import template
            </Button>
            <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="size-3.5" /> New campaign
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Active campaigns", value: running, detail: "calling right now" },
          { label: "Contacts reached", value: reached.toLocaleString(), detail: "across all campaigns" },
          { label: "Avg. connect rate", value: `${Math.round(connectRate)}%`, detail: "last 30 days" },
          { label: "Meetings booked", value: 42, detail: "12.4% of connects" },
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
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="all">All</TabsTrigger>
            <TabsTrigger value="running">Running</TabsTrigger>
            <TabsTrigger value="scheduled">Scheduled</TabsTrigger>
            <TabsTrigger value="draft">Drafts</TabsTrigger>
            <TabsTrigger value="completed">Completed</TabsTrigger>
          </TabsList>
        </Tabs>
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
                        {campaign.agentName} · {campaign.startDate}
                      </div>
                    </div>
                    <div className="flex items-center gap-1">
                      {campaign.status === "running" || campaign.status === "paused" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => toggle(campaign)}
                        >
                          {campaign.status === "running" ? (
                            <>
                              <Pause className="size-3" /> Pause
                            </>
                          ) : (
                            <>
                              <Play className="size-3" /> Resume
                            </>
                          )}
                        </Button>
                      ) : null}
                      {campaign.status === "draft" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => toast.success(`${campaign.name} scheduled`, {
                            description: "Calling starts at 9:00 AM in each contact's timezone.",
                          })}
                        >
                          <Play className="size-3" /> Launch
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
                          <DropdownMenuItem onSelect={() => toast("Campaign report (mock)")}>
                            <ArrowUpRight className="size-3.5" /> View report
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => toast("Campaign duplicated (mock)")}>
                            <Plus className="size-3.5" /> Duplicate
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            destructive
                            onSelect={() => toast("Archive is disabled in the prototype")}
                          >
                            Archive
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </div>
                  </div>

                  <div className="mt-3 grid gap-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
                    <div>
                      <div className="mb-1.5 flex items-center justify-between text-[9px]">
                        <span className="text-subtle-foreground">
                          {campaign.completed.toLocaleString()} of {campaign.contacts.toLocaleString()} contacted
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
              <Badge variant="outline">On</Badge>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="rounded-lg border border-border bg-surface-subtle p-3">
                <div className="flex items-center gap-1.5 text-[10px] font-medium">
                  <Clock className="size-3" /> 9:00 AM – 8:00 PM
                </div>
                <div className="mt-2 flex gap-0.5">
                  {Array.from({ length: 24 }).map((_, hour) => (
                    <span
                      key={hour}
                      className={cn(
                        "h-5 flex-1 rounded-[2px]",
                        hour >= 9 && hour < 20 ? "bg-[#b7e4c7]" : "bg-surface-strong"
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
                <span className="font-mono font-medium">3</span>
              </div>
              <div className="flex items-center justify-between text-[10px]">
                <span className="text-muted-foreground">Retry delay</span>
                <span className="font-mono font-medium">4h · 1d · 3d</span>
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
                "Do-not-call list synced daily",
                "Consent captured per campaign",
                "Recording disclosure at call start",
                "Opt-out handled automatically",
              ].map((item) => (
                <div key={item} className="flex items-center gap-2 text-[10px] text-muted-foreground">
                  <Check className="size-3 text-success" /> {item}
                </div>
              ))}
              <Button
                variant="ghost"
                size="xs"
                className="mt-1 px-0"
                onClick={() => toast("Compliance settings (mock)")}
              >
                Manage consent <ArrowUpRight className="size-3" />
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
        onCreate={(campaign) => {
          setCampaigns((current) => [campaign, ...current]);
          setCreateOpen(false);
          setTab("all");
          toast.success("Campaign created", {
            description: "Review the audience, then launch when you're ready.",
          });
        }}
      />
    </PageShell>
  );
}

function NewCampaignDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (campaign: Campaign) => void;
}) {
  const [name, setName] = React.useState("");
  const [agentId, setAgentId] = React.useState(agents[1]?.id ?? agents[0]?.id ?? "");
  const [contacts, setContacts] = React.useState("250");
  const [schedule, setSchedule] = React.useState("now");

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
                  <SelectItem value="custom">Pick a date</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>
          <button
            type="button"
            onClick={() => toast("CSV picker is mocked")}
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
              {schedule === "now" ? "Manual launch" : schedule === "tomorrow" ? "Oct 28" : "Custom"}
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
            disabled={!name.trim()}
            onClick={() => {
              const agent = agents.find((item) => item.id === agentId);
              onCreate({
                id: `camp_${Date.now()}`,
                name: name.trim(),
                agentName: agent?.name ?? "Unassigned agent",
                status: schedule === "now" ? "draft" : "scheduled",
                contacts: Number(contacts) || 0,
                completed: 0,
                connectRate: 0,
                startDate: schedule === "now" ? "Draft" : "Oct 28, 2026",
              });
              setName("");
            }}
          >
            Create campaign
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
