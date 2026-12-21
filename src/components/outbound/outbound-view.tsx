"use client";

import * as React from "react";
import {
  ArrowUpRight,
  CalendarDays,
  Check,
  Clock,
  Download,
  FileCheck2,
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
  CampaignAttempt,
  CampaignCall,
  CampaignContact,
  CampaignDispatchStatus,
  CampaignStats,
  DncEntry,
} from "@/lib/types";
import {
  createCampaign,
  createDncEntry,
  deleteCampaignContact,
  deleteDncEntry,
  dialCampaign,
  duplicateCampaign,
  getCampaignDispatch,
  getCampaignStats,
  importCampaignContactsCsv,
  listCampaignCalls,
  listCampaignContacts,
  listCampaigns,
  listDncEntries,
  pauseCampaign,
  reconcileCampaignAttempt,
  resumeCampaign,
  runCampaign,
  updateCampaignContactConsent,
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
import {
  createCampaignPlanLabel,
  getCampaignPlanningTimeZone,
  tomorrowCampaignPlan,
} from "@/lib/campaign-planning";
import { cn } from "@/lib/utils";
import { CampaignCsvPreflight } from "@/components/outbound/campaign-csv-preflight";

const statusMeta: Record<
  Campaign["status"],
  { label: string; variant: "success" | "warning" | "neutral" | "info" }
> = {
  running: { label: "Running", variant: "success" },
  paused: { label: "Paused", variant: "warning" },
  scheduled: { label: "Planned", variant: "info" },
  completed: { label: "Completed", variant: "neutral" },
  draft: { label: "Draft", variant: "warning" },
};

function requestKey(prefix: string): string {
  const random =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `${prefix}-${random}`;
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
  canEdit,
}: {
  items: Campaign[];
  stats: CampaignStats;
  agentItems: Agent[];
  canEdit: boolean;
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
  const [dialTarget, setDialTarget] = React.useState<Campaign | null>(null);
  const [contactsTarget, setContactsTarget] = React.useState<Campaign | null>(null);
  const campaignActions = React.useRef(new Map<string, HTMLButtonElement>());
  const contactsOpener = React.useRef<string | null>(null);
  const reportOpener = React.useRef<string | null>(null);
  const createOpener = React.useRef<HTMLButtonElement | null>(null);
  const outboundHeading = React.useRef<HTMLSpanElement>(null);

  function restoreDialogFocus(event: Event, opener: HTMLButtonElement | null | undefined) {
    // These controlled dialogs do not have a Radix DialogTrigger. The campaign
    // menu item also unmounts, so use its persistent Campaign actions button.
    event.preventDefault();
    if (document.activeElement?.closest('[role="dialog"], [role="alertdialog"]')) return;
    if (opener?.isConnected) {
      opener.focus({ preventScroll: true });
      if (document.activeElement === opener) return;
    }
    outboundHeading.current?.focus();
  }

  const filtered = campaigns.filter(
    (campaign) => tab === "all" || campaign.status === tab
  );
  const activeCampaign =
    campaigns.find((campaign) => campaign.status === "running") ??
    campaigns.find((campaign) => campaign.status === "scheduled") ??
    campaigns[0];
  const consented = campaigns.filter((campaign) => campaign.consentConfirmed).length;
  const workspaceTimeZone = React.useMemo(
    () => getCampaignPlanningTimeZone(summary.workspaceTimezone),
    [summary.workspaceTimezone]
  );
  const planLabel = React.useMemo(() => createCampaignPlanLabel(workspaceTimeZone), [workspaceTimeZone]);

  function replaceCampaign(updated: Campaign) {
    setCampaigns((current) =>
      current.map((item) => (item.id === updated.id ? updated : item))
    );
  }

  async function refreshStats() {
    setSummary(await getCampaignStats());
  }

  async function refreshCampaigns() {
    setCampaigns(await listCampaigns());
    await refreshStats();
  }

  async function runBatch(campaign: Campaign) {
    if (!canEdit || busyId) return;
    setBusyId(campaign.id);
    try {
      const result = await runCampaign(campaign.id, 5, requestKey("run"));
      replaceCampaign(result.campaign);
      await refreshStats();
      const detail = [
        `${result.enqueued} queued`,
        result.skipped ? `${result.skipped} skipped` : null,
        result.replayed ? "replayed request" : null,
      ]
        .filter(Boolean)
        .join(" · ");
      const reasons = Object.entries(result.skipReasons)
        .map(([reason, count]) => `${count} ${reason.replace(/_/g, " ")}`)
        .join(", ");
      toast.success(
        result.enqueued === 0 ? "No contacts were queued" : "Campaign work queued",
        {
          description: [detail, reasons].filter(Boolean).join(" · ") ||
            "Workers will dial eligible contacts and re-check every condition first.",
        }
      );
      if (contactsTarget?.id === campaign.id) {
        setContactsTarget(result.campaign);
      }
    } catch (cause) {
      toast.error("Could not run the campaign", {
        description: cause instanceof Error ? cause.message : "Check the carrier configuration.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function toggle(campaign: Campaign) {
    if (!canEdit || busyId) return;
    setBusyId(campaign.id);
    try {
      const updated =
        campaign.status === "running"
          ? await pauseCampaign(campaign.id)
          : await resumeCampaign(campaign.id);
      replaceCampaign(updated);
      await refreshStats();
      toast.success(
        `${updated.name} ${updated.status === "running" ? "started" : "paused"}`
      );
    } catch (cause) {
      toast.error("Campaign could not be updated", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function dial(campaign: Campaign, toNumber: string) {
    if (!canEdit || busyId) return;
    setBusyId(campaign.id);
    try {
      const result = await dialCampaign(
        campaign.id,
        toNumber,
        requestKey("dial")
      );
      replaceCampaign(result.campaign);
      await refreshStats();
      setDialTarget(null);
      toast.success(`Dial queued for ${toNumber}`, {
        description: result.duplicate
          ? "This number already has active dispatch work; no duplicate job was created."
          : "The worker re-checks consent, DNC, window and capacity before dialing.",
      });
    } catch (cause) {
      toast.error("Could not place the call", {
        description: cause instanceof Error ? cause.message : "Check the carrier configuration.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function duplicate(campaign: Campaign) {
    if (!canEdit || busyId) return;
    setBusyId(campaign.id);
    try {
      const copy = await duplicateCampaign(campaign.id);
      setCampaigns((current) => [...current, copy]);
      await refreshStats();
      setTab("all");
      toast.success("Campaign duplicated", {
        description: `${copy.name} is a draft. No contacts or consent records were copied.`,
      });
    } catch (cause) {
      toast.error("Campaign could not be duplicated", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function openReport(campaign: Campaign) {
    setReportCampaign(campaign);
    setReportCalls([]);
    setReportLoading(true);
    try {
      setReportCalls(await listCampaignCalls(campaign.id, 20));
    } catch (cause) {
      toast.error("Could not load campaign calls", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setReportLoading(false);
    }
  }

  async function addCampaign(
    input: Parameters<typeof createCampaign>[0],
    file?: File | null
  ) {
    if (!canEdit) return null;
    try {
      const created = await createCampaign(input);
      setCampaigns((current) => [created, ...current]);
      if (file) {
        try {
          const imported = await importCampaignContactsCsv(created.id, file);
          toast.success(`${imported.imported} contacts imported`, {
            description: [
              imported.skipped ? `${imported.skipped} duplicates skipped` : null,
              imported.invalid ? `${imported.invalid} invalid rows` : null,
              imported.dnc ? `${imported.dnc} already on do-not-call` : null,
            ]
              .filter(Boolean)
              .join(" · "),
          });
        } catch (cause) {
          toast.error("Campaign created, but the contacts could not be imported", {
            description: cause instanceof Error ? cause.message : "Check the CSV file.",
          });
        }
        await refreshCampaigns();
      } else {
        await refreshStats();
      }
      return created;
    } catch (cause) {
      toast.error("Could not create campaign", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
      return null;
    }
  }

  return (
    <PageShell>
      <PageHeader
        title={<span ref={outboundHeading} tabIndex={-1}>Outbound</span>}
        description={canEdit
          ? "Launch compliant outbound calling campaigns with imported contacts, retries, and calling windows."
          : "View campaigns, contacts, and reports. Your workspace access is read-only."}
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                const header = "phone,name\n";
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
            {canEdit ? (
              <Button
                variant="primary"
                size="sm"
                onClick={(event) => {
                  createOpener.current = event.currentTarget;
                  setCreateOpen(true);
                }}
              >
                <Plus className="size-3.5" /> New campaign
              </Button>
            ) : null}
          </>
        }
      />

      <div className="mb-5 grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          {
            label: "Active campaigns",
            value: summary.active,
            detail: `${summary.scheduled} planned`,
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
                ["scheduled", "Planned"],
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
                        {[campaign.agentName ?? "Unassigned agent", planLabel(campaign)]
                          .filter(Boolean)
                          .join(" · ")}
                      </div>
                      {campaign.pauseReason ? (
                        <div className="mt-1 text-[10px] text-warning">
                          Paused · {campaign.pauseReason.replace(/_/g, " ")}
                          {campaign.pauseReason === "license"
                            ? " — renew the license, then resume"
                            : ""}
                        </div>
                      ) : null}
                    </div>
                    <div className="flex w-full flex-wrap items-center justify-end gap-1 sm:w-auto sm:justify-start">
                      {canEdit && (campaign.status === "running" || campaign.status === "paused") ? (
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
                      {canEdit && campaign.status === "running" ? (
                        <Button
                          variant="secondary"
                          size="xs"
                          onClick={() => void runBatch(campaign)}
                          disabled={busy}
                        >
                          {busy ? (
                            <Loader2 className="size-3 animate-spin" />
                          ) : (
                            <PhoneOutgoing className="size-3" />
                          )}
                          Run batch
                        </Button>
                      ) : null}
                      {canEdit && (campaign.status === "draft" || campaign.status === "scheduled") ? (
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
                            ref={(button) => {
                              if (button) campaignActions.current.set(campaign.id, button);
                              else campaignActions.current.delete(campaign.id);
                            }}
                          >
                            <MoreHorizontal className="size-4" />
                          </button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end">
                          <DropdownMenuItem onSelect={() => {
                            reportOpener.current = campaign.id;
                            void openReport(campaign);
                          }}>
                            <ArrowUpRight className="size-3.5" /> View report
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => {
                            contactsOpener.current = campaign.id;
                            setContactsTarget(campaign);
                          }}>
                            <Users className="size-3.5" /> {canEdit ? "Contacts & imports" : "View contacts"}
                          </DropdownMenuItem>
                          {canEdit ? (
                            <>
                              <DropdownMenuItem onSelect={() => setDialTarget(campaign)}>
                                <PhoneOutgoing className="size-3.5" /> Dial a number
                              </DropdownMenuItem>
                              <DropdownMenuItem onSelect={() => duplicate(campaign)}>
                                <Plus className="size-3.5" /> Duplicate
                              </DropdownMenuItem>
                            </>
                          ) : null}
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
                {canEdit ? "Create a campaign or switch tabs." : "Campaigns will appear here when available."}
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
              <Badge variant={activeCampaign ? (activeCampaign.consentConfirmed ? "success" : "warning") : "neutral"}>
                {activeCampaign
                  ? activeCampaign.consentConfirmed
                    ? "On"
                    : "Review"
                  : "No campaign"}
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
                    : "No campaign selected"}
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
                  {activeCampaign ? activeCampaign.maxAttempts : "—"}
                </span>
              </div>
              <div className="flex items-center justify-between text-[10px]">
                <span className="text-muted-foreground">Retry delay</span>
                <span className="font-mono font-medium">
                  {activeCampaign ? retryLabel(activeCampaign.retryDelaysMinutes) : "—"}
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
                {canEdit ? "Manage do-not-call list" : "View do-not-call list"}{" "}
                <ArrowUpRight className="size-3" />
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
        open={canEdit && createOpen}
        onOpenChange={setCreateOpen}
        onCloseAutoFocus={(event) => restoreDialogFocus(event, createOpener.current)}
        agents={agentItems}
        workspaceTimeZone={workspaceTimeZone}
        onCreate={addCampaign}
      />

      <CampaignReportDialog
        campaign={reportCampaign}
        canEdit={canEdit}
        calls={reportCalls}
        loading={reportLoading}
        planLabel={reportCampaign ? planLabel(reportCampaign) : null}
        onOpenChange={(open) => {
          if (!open) setReportCampaign(null);
        }}
        onCloseAutoFocus={(event) => restoreDialogFocus(
          event, campaignActions.current.get(reportOpener.current ?? ""),
        )}
      />

      <DncDialog
        open={dncOpen}
        canEdit={canEdit}
        onOpenChange={setDncOpen}
        onChanged={refreshStats}
      />

      <DialDialog
        campaign={canEdit ? dialTarget : null}
        busy={Boolean(busyId)}
        onOpenChange={(open) => !open && setDialTarget(null)}
        onDial={dial}
      />

      <CampaignContactsDialog
        campaign={contactsTarget}
        canEdit={canEdit}
        busy={Boolean(busyId)}
        onOpenChange={(open) => !open && setContactsTarget(null)}
        onCloseAutoFocus={(event) => restoreDialogFocus(
          event, campaignActions.current.get(contactsOpener.current ?? ""),
        )}
        onChanged={refreshCampaigns}
        onRun={runBatch}
      />
    </PageShell>
  );
}

function DialDialog({
  campaign,
  busy,
  onOpenChange,
  onDial,
}: {
  campaign: Campaign | null;
  busy: boolean;
  onOpenChange: (open: boolean) => void;
  onDial: (campaign: Campaign, toNumber: string) => Promise<void>;
}) {
  const [toNumber, setToNumber] = React.useState("");

  React.useEffect(() => {
    if (!campaign) setToNumber("");
  }, [campaign]);

  async function submit() {
    if (!campaign || !toNumber.trim()) return;
    await onDial(campaign, toNumber.trim());
  }

  return (
    <Dialog open={Boolean(campaign)} onOpenChange={onOpenChange}>
      <DialogContent size="sm">
        <DialogHeader>
          <DialogTitle>Dial the next contact</DialogTitle>
          <DialogDescription>
            {campaign?.name ?? "Campaign"} dials one number at a time through the configured
            carrier. The number is checked against the do-not-call list first.
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          <Field label="Destination number" description="E.164 format, e.g. +14155550123.">
            <Input
              value={toNumber}
              onChange={(event) => setToNumber(event.target.value)}
              placeholder="+14155550123"
            />
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={busy || !toNumber.trim()}
            onClick={() => void submit()}
          >
            {busy ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Queue dial
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function NewCampaignDialog({
  open,
  onOpenChange,
  onCloseAutoFocus,
  agents,
  workspaceTimeZone,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus: (event: Event) => void;
  agents: Agent[];
  workspaceTimeZone: string | null;
  onCreate: (
    input: Parameters<typeof createCampaign>[0],
    file?: File | null
  ) => Promise<Campaign | null>;
}) {
  const [name, setName] = React.useState("");
  const [agentId, setAgentId] = React.useState("");
  const [file, setFile] = React.useState<File | null>(null);
  const [contactCount, setContactCount] = React.useState(0);
  const [schedule, setSchedule] = React.useState("manual");
  const [windowStart, setWindowStart] = React.useState("9");
  const [windowEnd, setWindowEnd] = React.useState("17");
  const [consent, setConsent] = React.useState(false);
  const [consentSource, setConsentSource] = React.useState("Written opt-in");
  const [submitting, setSubmitting] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    setName("");
    setAgentId(agents[0]?.id ?? "");
    setFile(null);
    setContactCount(0);
    setSchedule("manual");
    setWindowStart("9");
    setWindowEnd("17");
    setConsent(false);
    setConsentSource("Written opt-in");
    setSubmitting(false);
  }, [open, agents]);

  async function submit() {
    if (submitting || !name.trim() || !agentId) return;
    if (consent && !consentSource.trim()) {
      toast.error("Consent source is required");
      return;
    }
    const startDate = schedule === "tomorrow" ? tomorrowCampaignPlan(workspaceTimeZone) : null;
    if (schedule === "tomorrow" && !startDate) {
      toast.error("Could not resolve tomorrow at 9:00 AM in your workspace timezone", {
        description: "Create without a planned time, or check the workspace timezone in Settings.",
      });
      return;
    }
    setSubmitting(true);
    const created = await onCreate(
      {
        name: name.trim(),
        agentId,
        status: startDate ? "scheduled" : "draft",
        contacts: 0,
        startDate,
        callingWindowStart: Number(windowStart),
        callingWindowEnd: Number(windowEnd),
        maxAttempts: 3,
        retryDelaysMinutes: [240, 1440, 4320],
        consentConfirmed: consent,
        consentSource: consent ? consentSource : undefined,
      },
      file
    );
    setSubmitting(false);
    if (!created) return;
    onOpenChange(false);
    toast.success("Campaign created", {
      description:
        startDate
          ? "Planned time saved. Use Launch when you are ready to dial."
          : "Review your audience in Contacts & imports, then launch manually when ready.",
    });
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent onCloseAutoFocus={onCloseAutoFocus}>
        <DialogHeader>
          <DialogTitle>New outbound campaign</DialogTitle>
          <DialogDescription>
            Pick an agent and import contacts. Campaigns must be launched manually.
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
          <Field
            label="Planned launch time"
            description={
              workspaceTimeZone
                ? `Workspace time: ${workspaceTimeZone}. This is a plan only; it does not start dialing.`
                : "Workspace timezone unavailable. Create without a planned time and launch manually."
            }
          >
            <Select value={schedule} onValueChange={setSchedule}>
              <SelectTrigger aria-label="Planned launch time">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="manual">No planned time</SelectItem>
                <SelectItem value="tomorrow" disabled={!workspaceTimeZone}>
                  Tomorrow, 9:00 AM
                </SelectItem>
              </SelectContent>
            </Select>
          </Field>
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
          <label className="flex w-full cursor-pointer items-center gap-3 rounded-lg border border-dashed border-border-strong bg-surface-subtle/60 px-4 py-4 text-left transition hover:border-foreground/30">
            <span className="grid size-8 place-items-center rounded-lg bg-surface text-muted-foreground">
              <Upload className="size-4" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block text-[11px] font-medium">
                {file ? file.name : "Upload a contact list"}
              </span>
              <span className="block text-[10px] text-muted-foreground">
                CSV with a phone column and optional name. Contacts are imported and checked
                against the do-not-call list when the campaign is created.
              </span>
            </span>
            <input
              type="file"
              accept=".csv,text/csv"
              className="sr-only"
              onChange={(event) => {
                const selected = event.target.files?.[0] ?? null;
                setFile(selected);
                if (!selected) {
                  setContactCount(0);
                  return;
                }
                const reader = new FileReader();
                reader.onload = () => {
                  const text = typeof reader.result === "string" ? reader.result : "";
                  const rows = text
                    .split(/\r?\n/)
                    .map((line) => line.trim())
                    .filter(Boolean);
                  const count = Math.max(0, rows.length - 1);
                  setContactCount(count);
                  toast.success(`${count} rows loaded from ${selected.name}`);
                };
                reader.onerror = () => {
                  setFile(null);
                  setContactCount(0);
                  toast.error("Could not read the contact file");
                };
                reader.readAsText(selected);
                event.target.value = "";
              }}
            />
          </label>
          <label className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle p-3 text-[10px] leading-relaxed">
            <input
              type="checkbox"
              className="mt-0.5 size-3.5 accent-foreground"
              checked={consent}
              onChange={(event) => setConsent(event.target.checked)}
            />
            <span className="min-w-0 flex-1">
              <span className="block font-medium">Calling consent is confirmed</span>
              <span className="block text-muted-foreground">
                Required before the worker can dial. Record where the consent came from.
              </span>
              {consent ? (
                <span className="mt-2 block">
                  <Input
                    value={consentSource}
                    onChange={(event) => setConsentSource(event.target.value)}
                    placeholder="e.g. Web form opt-in"
                    className="h-8"
                  />
                </span>
              ) : null}
            </span>
          </label>
          <div className="grid grid-cols-2 gap-2 rounded-lg border border-border bg-surface-subtle p-3 text-[10px]">
            <div className="flex items-center gap-1.5">
              <Users className="size-3 text-muted-foreground" />
              {file ? `${contactCount} rows in ${file.name}` : "No contacts selected"}
            </div>
            <div className="flex items-center gap-1.5">
              <CalendarDays className="size-3 text-muted-foreground" />{" "}
              {schedule === "tomorrow" ? "Planned for tomorrow" : "No planned time"}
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

const contactStatusMeta: Record<
  CampaignContact["status"],
  { label: string; variant: "neutral" | "info" | "success" | "warning" | "danger" }
> = {
  pending: { label: "Pending", variant: "neutral" },
  dialed: { label: "Dialed", variant: "info" },
  in_progress: { label: "In progress", variant: "info" },
  dialing: { label: "Dialing", variant: "info" },
  ambiguous: { label: "Uncertain", variant: "warning" },
  completed: { label: "Completed", variant: "success" },
  dnc: { label: "Do not call", variant: "warning" },
  failed: { label: "Failed", variant: "danger" },
};

function CampaignContactsDialog({
  campaign,
  canEdit,
  busy,
  onOpenChange,
  onCloseAutoFocus,
  onChanged,
  onRun,
}: {
  campaign: Campaign | null;
  canEdit: boolean;
  busy: boolean;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus: (event: Event) => void;
  onChanged: () => Promise<void>;
  onRun: (campaign: Campaign) => Promise<void>;
}) {
  const [contacts, setContacts] = React.useState<CampaignContact[]>([]);
  const [dispatch, setDispatch] = React.useState<CampaignDispatchStatus | null>(null);
  const [loading, setLoading] = React.useState(false);
  const [importing, setImporting] = React.useState(false);
  const [preflightFor, setPreflightFor] = React.useState<string | null>(null);
  const [mappedImporting, setMappedImporting] = React.useState(false);
  const previewTrigger = React.useRef<HTMLButtonElement>(null);
  const previewOpen = canEdit && campaign !== null && preflightFor === campaign.id;

  function closePreview() {
    setPreflightFor(null);
    window.requestAnimationFrame(() => previewTrigger.current?.focus());
  }
  const [removingId, setRemovingId] = React.useState<number | null>(null);
  const [reconcilingId, setReconcilingId] = React.useState<number | null>(null);

  async function load() {
    if (!campaign) return;
    setLoading(true);
    try {
      const [loadedContacts, loadedDispatch] = await Promise.all([
        listCampaignContacts(campaign.id, { limit: 200 }),
        getCampaignDispatch(campaign.id),
      ]);
      setContacts(loadedContacts);
      setDispatch(loadedDispatch);
    } catch (cause) {
      toast.error("Could not load campaign contacts", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setLoading(false);
    }
  }

  async function resolveAttempt(
    attempt: CampaignAttempt,
    resolution: "no_call" | "call_placed" | "cancelled"
  ) {
    if (!canEdit || !campaign || reconcilingId !== null) return;
    if (attempt.carrierRequestState === "reject_conflict" && resolution !== "cancelled") return;
    const providerCallId =
      resolution === "call_placed"
        ? (window.prompt(
            "Carrier call SID for this attempt",
            attempt.providerCallId
          ) ?? "").trim()
        : "";
    if (resolution === "call_placed" && !providerCallId) return;
    setReconcilingId(attempt.id);
    try {
      await reconcileCampaignAttempt(
        campaign.id,
        attempt.id,
        resolution,
        providerCallId,
        `Operator reconciliation from the campaign console`
      );
      toast.success("Attempt reconciled", {
        description:
          resolution === "no_call"
            ? "A safe retry is queued when the attempt limit allows it."
            : resolution === "call_placed"
              ? "The existing carrier call is attached; callbacks will finish the lifecycle."
              : "The contact was closed without another dial.",
      });
      await onChanged();
      await load();
    } catch (cause) {
      toast.error("Could not reconcile the attempt", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setReconcilingId(null);
    }
  }

  React.useEffect(() => {
    if (!campaign) {
      setContacts([]);
      setPreflightFor(null);
      return;
    }
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [campaign?.id]);

  async function importFile(file: File) {
    if (!canEdit || !campaign || importing) return;
    setImporting(true);
    try {
      const result = await importCampaignContactsCsv(campaign.id, file);
      toast.success(`${result.imported} contacts imported`, {
        description: [
          result.skipped ? `${result.skipped} duplicates skipped` : null,
          result.invalid ? `${result.invalid} invalid rows` : null,
          result.dnc ? `${result.dnc} already on do-not-call` : null,
        ]
          .filter(Boolean)
          .join(" · "),
      });
      await onChanged();
      await load();
    } catch (cause) {
      toast.error("Could not import contacts", {
        description: cause instanceof Error ? cause.message : "Check the CSV file.",
      });
    } finally {
      setImporting(false);
    }
  }

  async function remove(contact: CampaignContact) {
    if (!canEdit || !campaign || removingId !== null) return;
    setRemovingId(contact.id);
    try {
      await deleteCampaignContact(campaign.id, contact.id);
      setContacts((current) => current.filter((item) => item.id !== contact.id));
      await onChanged();
      toast.success(`${contact.phone} removed`);
    } catch (cause) {
      toast.error("Could not remove the contact", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setRemovingId(null);
    }
  }

  async function run() {
    if (!canEdit || !campaign) return;
    await onRun(campaign);
    await load();
  }

  const counts = contacts.reduce<Record<string, number>>((totals, contact) => {
    totals[contact.status] = (totals[contact.status] ?? 0) + 1;
    return totals;
  }, {});

  return (
    <Dialog open={Boolean(campaign)} onOpenChange={(open) => {
      if (open || !mappedImporting) onOpenChange(open);
    }}>
      <DialogContent className="sm:max-w-2xl" onCloseAutoFocus={onCloseAutoFocus}>
        {campaign ? (
          <>
            <DialogHeader>
              <DialogTitle>Contacts · {campaign.name}</DialogTitle>
              <DialogDescription>
                {canEdit
                  ? "Preview a CSV without dialing, or manage the campaign audience and dispatch."
                  : "Review the campaign audience and dispatch."}
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              {previewOpen ? (
                <CampaignCsvPreflight
                  key={campaign.id}
                  campaignId={campaign.id}
                  onClose={closePreview}
                  onWritePending={setMappedImporting}
                  onImported={async () => {
                    await Promise.all([onChanged(), load()]);
                  }}
                />
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  {canEdit ? (
                    <>
                      <Button asChild variant="secondary" size="sm">
                        <button
                          ref={previewTrigger}
                          type="button"
                          disabled={importing}
                          onClick={() => setPreflightFor(campaign.id)}
                        >
                          <FileCheck2 aria-hidden="true" className="size-3.5" />
                          Preview CSV
                        </button>
                      </Button>
                      <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-dashed border-border-strong bg-surface-subtle/60 px-3 py-2 text-[11px] font-medium transition hover:border-foreground/30">
                        {importing ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <Upload className="size-3.5" />
                        )}
                        Import CSV
                        <input
                          type="file"
                          accept=".csv,text/csv"
                          className="sr-only"
                          disabled={importing}
                          onChange={(event) => {
                            const file = event.target.files?.[0];
                            event.target.value = "";
                            if (file) void importFile(file);
                          }}
                        />
                      </label>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => void run()}
                        disabled={busy || campaign.status !== "running"}
                      >
                        {busy ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <PhoneOutgoing className="size-3.5" />
                        )}
                        Run next batch
                      </Button>
                    </>
                  ) : null}
                  <span className="ml-auto text-[10px] text-muted-foreground">
                    {contacts.length} contacts · {counts.pending ?? 0} pending ·{" "}
                    {counts.dnc ?? 0} do-not-call
                  </span>
                </div>
              )}

              {dispatch ? (
                <div className="rounded-lg border border-border bg-surface-subtle p-3">
                  <div className="flex items-center justify-between text-[10px] font-medium">
                    <span>Dispatch queue</span>
                    <span className="font-mono text-muted-foreground">
                      {dispatch.progress.terminal} finished · {dispatch.progress.attempts.terminal ?? 0}{" "}
                      attempts closed
                    </span>
                  </div>
                  <div className="mt-2 grid grid-cols-3 gap-2 sm:grid-cols-6">
                    {[
                      ["queued", dispatch.progress.queued],
                      ["claimed", dispatch.progress.claimed],
                      ["dialing", dispatch.progress.dialing],
                      ["accepted", dispatch.progress.accepted],
                      ["uncertain", dispatch.progress.ambiguous],
                      ["blocked", dispatch.progress.blocked],
                    ].map(([label, value]) => (
                      <div
                        key={String(label)}
                        className="rounded-md border border-border bg-surface px-2 py-1.5 text-center"
                      >
                        <div className="font-mono text-xs font-medium">{value}</div>
                        <div className="text-[9px] capitalize text-muted-foreground">{label}</div>
                      </div>
                    ))}
                  </div>
                  {dispatch.progress.pauseReason ? (
                    <p className="mt-2 text-[10px] text-warning">
                      Paused: {dispatch.progress.pauseReason.replace(/_/g, " ")}
                    </p>
                  ) : null}
                  {dispatch.progress.lastError ? (
                    <p className="mt-1 truncate text-[10px] text-muted-foreground">
                      Last issue: {dispatch.progress.lastError}
                    </p>
                  ) : null}
                  {dispatch.attempts.length > 0 ? (
                    <div className="mt-3 space-y-1.5 border-t border-border pt-2">
                      <div className="text-[10px] font-medium">Attempts</div>
                      {dispatch.attempts.slice(0, 12).map((attempt) => (
                        <div
                          key={attempt.id}
                          className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface px-2 py-1.5 text-[10px]"
                        >
                          <span className="font-mono">{attempt.phone}</span>
                          <span className="text-muted-foreground">
                            #{attempt.attemptNumber}
                          </span>
                          <Badge
                            variant={
                              attempt.status === "ambiguous" ||
                              attempt.carrierRequestState === "reject_conflict"
                                ? "warning"
                                : "neutral"
                            }
                          >
                            {attempt.carrierRequestState === "reject_conflict"
                              ? "Review carrier"
                              : attempt.status}
                          </Badge>
                          {attempt.outcome ? (
                            <span className="truncate text-muted-foreground">
                              {attempt.outcome}
                            </span>
                          ) : null}
                          {canEdit && attempt.carrierRequestState === "reject_conflict" ? (
                            <Button
                              className="ml-auto"
                              variant="ghost"
                              size="xs"
                              disabled={reconcilingId === attempt.id}
                              onClick={() => void resolveAttempt(attempt, "cancelled")}
                            >
                              Close contact without redial
                            </Button>
                          ) : canEdit && (attempt.status === "ambiguous" ||
                          attempt.status === "dialing" ||
                          attempt.status === "claimed") ? (
                            <span className="ml-auto flex max-w-full flex-wrap justify-end gap-1">
                              <Button
                                variant="ghost"
                                size="xs"
                                disabled={reconcilingId === attempt.id}
                                onClick={() => void resolveAttempt(attempt, "no_call")}
                              >
                                No call · retry
                              </Button>
                              <Button
                                variant="ghost"
                                size="xs"
                                disabled={reconcilingId === attempt.id}
                                onClick={() => void resolveAttempt(attempt, "call_placed")}
                              >
                                Call placed
                              </Button>
                              <Button
                                variant="ghost"
                                size="xs"
                                disabled={reconcilingId === attempt.id}
                                onClick={() => void resolveAttempt(attempt, "cancelled")}
                              >
                                Close
                              </Button>
                            </span>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}

              <div className="max-h-80 overflow-y-auto rounded-lg border border-border">
                {loading ? (
                  <div className="flex items-center gap-2 px-3 py-6 text-[11px] text-muted-foreground">
                    <Loader2 className="size-3.5 animate-spin" /> Loading contacts...
                  </div>
                ) : contacts.length === 0 ? (
                  <div className="px-3 py-8 text-center text-[11px] text-muted-foreground">
                    {canEdit
                      ? "No contacts yet. Import a CSV with a phone column to build the audience."
                      : "No contacts yet."}
                  </div>
                ) : (
                  contacts.map((contact) => {
                    const meta = contactStatusMeta[contact.status];
                    return (
                      <div
                        key={contact.id}
                        className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2.5 text-[10px] last:border-0"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="font-mono text-[11px] font-medium">{contact.phone}</div>
                          <div className="text-[9px] text-muted-foreground">
                            {contact.name || "No name"} · {contact.attempts} attempt
                            {contact.attempts === 1 ? "" : "s"}
                          </div>
                          {contact.lastOutcome ? (
                            <div className="mt-0.5 truncate text-[9px] text-muted-foreground">
                              Last: {contact.lastOutcome}
                            </div>
                          ) : null}
                          {canEdit && contact.consentConfirmed !== true ? (
                            <button
                              type="button"
                              className="mt-1 text-[9px] text-info underline"
                              onClick={() => void (async () => {
                                if (!canEdit || !campaign) return;
                                try {
                                  await updateCampaignContactConsent(
                                    campaign.id,
                                    contact.id,
                                    true,
                                    "Console confirmation"
                                  );
                                  toast.success("Consent recorded");
                                  await load();
                                } catch (cause) {
                                  toast.error("Could not record consent", {
                                    description: cause instanceof Error ? cause.message : "Check the API connection.",
                                  });
                                }
                              })()}
                            >
                              Confirm consent
                            </button>
                          ) : null}
                        </div>
                        <Badge variant={meta.variant} dot>
                          {meta.label}
                        </Badge>
                        {canEdit ? (
                          <Button
                            variant="ghost"
                            size="icon-sm"
                            aria-label={`Remove ${contact.phone}`}
                            disabled={removingId === contact.id}
                            onClick={() => void remove(contact)}
                          >
                            {removingId === contact.id ? (
                              <Loader2 className="size-3.5 animate-spin" />
                            ) : (
                              <Trash2 className="size-3.5" />
                            )}
                          </Button>
                        ) : null}
                      </div>
                    );
                  })
                )}
              </div>

              <p className="text-[10px] leading-relaxed text-muted-foreground">
                Workers queue eligible contacts and re-check consent, DNC, calling window, attempt
                limits and capacity immediately before every dial. Calls with an uncertain carrier
                outcome stay unresolved until a callback or explicit reconciliation.
              </p>
            </DialogBody>
            <DialogFooter>
              <Button variant="ghost" size="sm" disabled={mappedImporting} onClick={() => onOpenChange(false)}>
                Close
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function CampaignReportDialog({
  campaign,
  canEdit,
  calls,
  loading,
  planLabel,
  onOpenChange,
  onCloseAutoFocus,
}: {
  campaign: Campaign | null;
  canEdit: boolean;
  calls: CampaignCall[];
  loading: boolean;
  planLabel: string | null;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus: (event: Event) => void;
}) {
  return (
    <Dialog open={Boolean(campaign)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl" onCloseAutoFocus={onCloseAutoFocus}>
        {campaign ? (
          <>
            <DialogHeader>
              <DialogTitle>{campaign.name}</DialogTitle>
              <DialogDescription>
                {campaign.agentName ?? "Unassigned agent"} ·{" "}
                {planLabel ?? statusMeta[campaign.status].label}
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
                      {canEdit
                        ? "No calls yet. Launch the campaign and dial the first contact."
                        : "No calls yet."}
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
  canEdit,
  onOpenChange,
  onChanged,
}: {
  open: boolean;
  canEdit: boolean;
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
    listDncEntries()
      .then((items) => setEntries(items))
      .catch((cause: unknown) => {
        toast.error("Could not load the do-not-call list", {
          description: cause instanceof Error ? cause.message : "Check the API connection.",
        });
      })
      .finally(() => setLoading(false));
  }, [open]);

  async function add() {
    if (!canEdit || saving || !phone.trim()) return;
    setSaving(true);
    try {
      const entry = await createDncEntry({ phone: phone.trim(), reason });
      setEntries((current) => [entry, ...current]);
      setPhone("");
      await onChanged();
      toast.success(`${entry.phone} added to the do-not-call list`);
    } catch (cause) {
      toast.error("Number could not be added to the DNC list", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function remove(entry: DncEntry) {
    if (!canEdit) return;
    try {
      await deleteDncEntry(entry.id);
      setEntries((current) => current.filter((item) => item.id !== entry.id));
      await onChanged();
      toast.success(`${entry.phone} removed from the do-not-call list`);
    } catch (cause) {
      toast.error("Number could not be removed", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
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
          {canEdit ? (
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
          ) : null}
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
                  {canEdit ? (
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label={`Remove ${entry.phone}`}
                      onClick={() => remove(entry)}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  ) : null}
                </div>
              ))
            )}
          </div>
          {canEdit ? (
            <p className="text-[10px] leading-relaxed text-muted-foreground">
              New entries are saved as digits. Different formatting does not create a second
              entry for the same number.
            </p>
          ) : null}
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
