"use client";

import * as React from "react";
import {
  ArrowDownLeft,
  ArrowUpRight,
  AudioLines,
  Check,
  Copy,
  MoreHorizontal,
  Phone,
  PhoneCall as PhoneCallIcon,
  Plus,
  Radio,
  Search,
  Trash2,
  Wifi,
} from "lucide-react";
import { toast } from "sonner";
import type {
  Agent,
  CallStatus,
  PhoneCall,
  PhoneNumber,
  TelephonyCarrier,
  TelephonyStats,
  TwilioVoiceStartupState,
} from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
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
import { CallRecordingPanel } from "@/components/telephony/call-recording-panel";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  assignPhoneNumberAgent,
  createPhoneNumber,
  deletePhoneNumber,
  placeTestCall,
  type NewPhoneNumber,
} from "@/lib/oneone-api";
import { cn, formatCurrency } from "@/lib/utils";

const providerStyles: Record<string, string> = {
  Twilio: "bg-[#fdf0ef] text-[#b23b34]",
  Telnyx: "bg-[#eef7ef] text-[#237a43]",
  "SIP trunk": "bg-[#eef3ff] text-[#2d5bb8]",
};

const carrierMeta: Record<
  TelephonyCarrier["provider"],
  { description: string; icon: typeof Phone; tone: string }
> = {
  Twilio: {
    description: "Buy local and toll-free numbers in 100+ countries. SMS included.",
    icon: Phone,
    tone: "bg-[#fdf0ef] text-[#b23b34]",
  },
  Telnyx: {
    description: "Low-latency SIP and programmable voice with competitive rates.",
    icon: Wifi,
    tone: "bg-[#eef7ef] text-[#237a43]",
  },
  "SIP trunk": {
    description: "Point your existing PBX at the Pipecat media edge.",
    icon: Radio,
    tone: "bg-[#eef3ff] text-[#2d5bb8]",
  },
};

const voiceStartupLabel: Record<TwilioVoiceStartupState, string> = {
  unobserved: "AI startup not observed",
  not_answered: "Carrier did not connect",
  answered: "Carrier answered · AI readiness not recorded",
  agent_ready: "Carrier answered · AI engine ready",
};

const callStatusVariant: Record<
  CallStatus,
  "neutral" | "success" | "warning" | "danger" | "info"
> = {
  in_progress: "info",
  completed: "success",
  missed: "warning",
  voicemail: "neutral",
  failed: "danger",
};

const callStatusLabel: Record<CallStatus, string> = {
  in_progress: "In progress",
  completed: "Completed",
  missed: "Missed",
  voicemail: "Voicemail",
  failed: "Failed",
};

const countryOptions = [
  { value: "us", label: "United States" },
  { value: "uk", label: "United Kingdom" },
  { value: "ca", label: "Canada" },
  { value: "au", label: "Australia" },
] as const;

const carrierOptions = [
  { value: "twilio", label: "Twilio · $1.15/mo", provider: "Twilio" as const },
  { value: "telnyx", label: "Telnyx · $1.00/mo", provider: "Telnyx" as const },
  {
    value: "sip",
    label: "SIP trunk · bring your own",
    provider: "SIP trunk" as const,
  },
];

function carrierValue(provider: PhoneNumber["provider"]) {
  if (provider === "Telnyx") return "telnyx";
  if (provider === "SIP trunk") return "sip";
  return "twilio";
}

function monthlyFor(provider: PhoneNumber["provider"]) {
  if (provider === "Twilio") return 1.15;
  if (provider === "Telnyx") return 1;
  return 0;
}

function formatMonthly(cost: number) {
  return cost > 0 ? `$${cost.toFixed(2)} / mo` : "-";
}

function callDuration(seconds: number) {
  if (seconds <= 0) return "—";
  const minutes = Math.floor(seconds / 60);
  const remaining = seconds % 60;
  return `${minutes}:${remaining.toString().padStart(2, "0")}`;
}

function relativeCallTime(iso: string) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "recently";
  const minutes = Math.max(0, Math.round((Date.now() - date.getTime()) / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  return `${days}d ago`;
}

export function PhoneNumbersView({
  items,
  agentItems,
  calls,
  stats,
  carriers,
}: {
  items: PhoneNumber[];
  agentItems: Agent[];
  calls: PhoneCall[];
  stats: TelephonyStats;
  carriers: TelephonyCarrier[];
}) {
  const [numbers, setNumbers] = React.useState(items);
  const [recentCalls, setRecentCalls] = React.useState(calls);
  const [buyOpen, setBuyOpen] = React.useState(false);
  const [buyProvider, setBuyProvider] = React.useState<PhoneNumber["provider"]>("Twilio");
  const [testNumber, setTestNumber] = React.useState<PhoneNumber | null>(null);
  const [recordingCall, setRecordingCall] = React.useState<PhoneCall | null>(null);
  const [query, setQuery] = React.useState("");
  const [callFilter, setCallFilter] = React.useState<"all" | "inbound" | "outbound">(
    "all"
  );

  const filtered = numbers.filter((number) =>
    `${number.number} ${number.label} ${number.provider} ${number.region}`
      .toLowerCase()
      .includes(query.toLowerCase())
  );
  const visibleCalls = recentCalls
    .filter((call) => callFilter === "all" || call.direction === callFilter)
    .slice(0, 10);
  const active = numbers.filter((number) => number.status === "active").length;
  const inbound = numbers.reduce((sum, number) => sum + number.inbound, 0);
  const providerCount = new Set(numbers.map((number) => number.provider)).size;

  async function handleAssign(number: PhoneNumber, value: string) {
    const agentId = value === "unassigned" ? null : value;
    try {
      const updated = await assignPhoneNumberAgent(number.id, agentId);
      setNumbers((current) =>
        current.map((item) => (item.id === updated.id ? updated : item))
      );
      toast.success(
        agentId ? `Number attached to ${updated.agentName ?? "agent"}` : "Number unassigned"
      );
    } catch (cause) {
      toast.error("Could not assign the number", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
  }

  async function handleBuy(input: NewPhoneNumber) {
    try {
      const created = await createPhoneNumber(input);
      setNumbers((current) => [created, ...current]);
      toast.success(`${created.number} added`, {
        description: "The number is stored and ready to attach to an agent.",
      });
    } catch (cause) {
      toast.error("Could not add the number", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
  }

  async function handleRelease(number: PhoneNumber) {
    try {
      await deletePhoneNumber(number.id);
      setNumbers((current) => current.filter((item) => item.id !== number.id));
      setRecentCalls((current) =>
        current.filter((call) => call.phoneNumberId !== number.id)
      );
      toast.success(`${number.number} released`, {
        description: "The number and its call history were removed.",
      });
    } catch (cause) {
      toast.error("Could not release the number", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
  }

  async function handleTestCall(number: PhoneNumber, toNumber: string) {
    try {
      const call = await placeTestCall(number.id, toNumber);
      setRecentCalls((current) => [call, ...current]);
      setTestNumber(null);
      toast.success("Test call placed", {
        description: `Dialing ${call.toNumber} from ${number.number}.`,
      });
    } catch (cause) {
      toast.error("Could not place the test call", {
        description: cause instanceof Error ? cause.message : "Check the carrier configuration.",
      });
    }
  }

  function connectSip() {
    setBuyProvider("SIP trunk");
    setBuyOpen(true);
  }

  return (
    <PageShell>
      <PageHeader
        title="Phone Numbers"
        description="Bring your own numbers or buy new ones, then attach them to agents."
        actions={
          <>
            <Button variant="secondary" size="sm" onClick={connectSip}>
              <Radio className="size-3.5" /> Connect SIP
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                setBuyProvider("Twilio");
                setBuyOpen(true);
              }}
            >
              <Plus className="size-3.5" /> Add number
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Numbers", value: numbers.length, detail: `${providerCount} providers` },
          { label: "Active", value: active, detail: "routing calls now" },
          { label: "Inbound calls", value: inbound, detail: "last 7 days" },
          {
            label: "Connect rate",
            value: `${stats.connectRate.toFixed(1)}%`,
            detail: `${stats.callsLogged} calls logged`,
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

      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
          <div className="relative min-w-[200px] max-w-[340px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
            <Input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search numbers, labels, or regions..."
              className="h-8 pl-8 text-xs"
            />
          </div>
          <span className="ml-auto text-[10px] text-subtle-foreground">
            {filtered.length} numbers
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] text-left">
            <thead>
              <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                <th className="px-4 py-2.5 font-medium">Number</th>
                <th className="px-3 py-2.5 font-medium">Provider</th>
                <th className="px-3 py-2.5 font-medium">Assigned agent</th>
                <th className="px-3 py-2.5 font-medium">Calls · 7d</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5 font-medium">Cost</th>
                <th className="w-10 px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {filtered.map((number) => (
                <tr
                  key={number.id}
                  className="group border-b border-border last:border-0 hover:bg-surface-subtle/50"
                >
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2.5">
                      <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-surface-strong">
                        <Phone className="size-3.5 text-muted-foreground" />
                      </span>
                      <div>
                        <div className="font-mono text-[11px] font-medium">{number.number}</div>
                        <div className="text-[10px] text-subtle-foreground">
                          {number.label} · {number.region}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <span
                      className={cn(
                        "inline-flex h-5 items-center rounded px-1.5 text-[10px] font-medium",
                        providerStyles[number.provider]
                      )}
                    >
                      {number.provider}
                    </span>
                  </td>
                  <td className="px-3 py-3">
                    <Select
                      value={number.agentId ?? "unassigned"}
                      onValueChange={(value) => void handleAssign(number, value)}
                    >
                      <SelectTrigger className="h-8 w-[190px] text-[11px]">
                        <SelectValue placeholder="Unassigned">
                          {number.agentId
                            ? number.agentName ??
                              agentItems.find((agent) => agent.id === number.agentId)?.name ??
                              number.agentId
                            : "Unassigned"}
                        </SelectValue>
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="unassigned">Unassigned</SelectItem>
                        {agentItems.map((agent) => (
                          <SelectItem key={agent.id} value={agent.id}>
                            {agent.name}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </td>
                  <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                    {number.inbound}
                  </td>
                  <td className="px-3 py-3">
                    <Badge
                      variant={
                        number.status === "active"
                          ? "success"
                          : number.status === "paused"
                            ? "warning"
                            : "neutral"
                      }
                      dot
                    >
                      {number.status === "active"
                        ? "Active"
                        : number.status === "paused"
                          ? "Paused"
                          : "Provisioning"}
                    </Badge>
                  </td>
                  <td className="px-3 py-3 font-mono text-[10px] text-muted-foreground">
                    {number.monthly}
                  </td>
                  <td className="px-3 py-3">
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <button
                          type="button"
                          className="grid size-7 place-items-center rounded-md text-muted-foreground opacity-0 transition hover:bg-surface-strong hover:text-foreground group-hover:opacity-100"
                          aria-label="Number actions"
                        >
                          <MoreHorizontal className="size-4" />
                        </button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem onSelect={() => setTestNumber(number)}>
                          <PhoneCallIcon className="size-3.5" /> Test call
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onSelect={() => {
                            if (navigator.clipboard)
                              void navigator.clipboard.writeText(number.number);
                            toast.success("Number copied");
                          }}
                        >
                          <Copy className="size-3.5" /> Copy number
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          destructive
                          onSelect={() => void handleRelease(number)}
                        >
                          <Trash2 className="size-3.5" /> Release
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {filtered.length === 0 ? (
          <div className="px-4 py-12 text-center text-xs text-muted-foreground">
            No numbers match that search.
          </div>
        ) : null}
      </Card>

      <div className="mt-5 grid gap-3 lg:grid-cols-3">
        {carriers.map((carrier) => {
          const meta = carrierMeta[carrier.provider];
          const Icon = meta.icon;
          return (
            <Card key={carrier.provider}>
              <CardContent className="flex items-start gap-3 p-4">
                <span className={cn("grid size-9 shrink-0 place-items-center rounded-lg", meta.tone)}>
                  <Icon className="size-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <h3 className="text-xs font-semibold">{carrier.provider}</h3>
                    <Badge
                      variant={
                        carrier.mode === "unconfigured"
                          ? "neutral"
                          : carrier.mode === "byok"
                            ? "purple"
                            : "success"
                      }
                      dot
                    >
                      {carrier.mode === "unconfigured"
                        ? "Not configured"
                        : carrier.mode === "byok"
                          ? "BYOK"
                          : "Connected"}
                    </Badge>
                  </div>
                  <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                    {meta.description}
                  </p>
                  <p className="mt-1 text-[9px] leading-relaxed text-subtle-foreground">
                    {carrier.detail}
                  </p>
                  <div className="mt-2 flex items-center justify-between gap-2">
                    <Button
                      variant="ghost"
                      size="xs"
                      className="px-0"
                      onClick={() => {
                        setBuyProvider(carrier.provider);
                        setBuyOpen(true);
                      }}
                    >
                      Manage <ArrowUpRight className="size-3" />
                    </Button>
                    <span className="font-mono text-[10px] text-subtle-foreground">
                      {carrier.numbers} {carrier.numbers === 1 ? "number" : "numbers"}
                    </span>
                  </div>
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>

      <Card className="mt-5 overflow-hidden">
        <div className="flex flex-wrap items-center gap-3 border-b border-border px-4 py-3">
          <div>
            <h2 className="text-xs font-semibold">Recent calls</h2>
            <p className="mt-0.5 text-[10px] text-muted-foreground">
              Inbound and outbound activity across every carrier.
            </p>
          </div>
          <div className="ml-auto flex items-center gap-0.5 rounded-full border border-border bg-surface-subtle p-0.5 text-[10px]">
            {(["all", "inbound", "outbound"] as const).map((filter) => (
              <button
                key={filter}
                type="button"
                onClick={() => setCallFilter(filter)}
                className={cn(
                  "rounded-full px-2.5 py-1 capitalize transition-colors",
                  callFilter === filter
                    ? "bg-foreground font-medium text-white"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                {filter}
              </button>
            ))}
          </div>
          <span className="text-[10px] text-subtle-foreground">
            {visibleCalls.length} of {recentCalls.length}
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] text-left">
            <thead>
              <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                <th className="px-4 py-2.5 font-medium">Direction</th>
                <th className="px-3 py-2.5 font-medium">Line</th>
                <th className="px-3 py-2.5 font-medium">Agent</th>
                <th className="px-3 py-2.5 font-medium">Outcome</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5 font-medium">Duration</th>
                <th className="px-3 py-2.5 font-medium">Cost</th>
                <th className="px-3 py-2.5 font-medium">When</th>
                <th className="px-3 py-2.5 font-medium">Recording</th>
              </tr>
            </thead>
            <tbody>
              {visibleCalls.map((call) => (
                <tr
                  key={call.id}
                  className="border-b border-border last:border-0 hover:bg-surface-subtle/50"
                >
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2">
                      <span
                        className={cn(
                          "grid size-7 shrink-0 place-items-center rounded-md",
                          call.direction === "inbound"
                            ? "bg-success-soft text-success"
                            : "bg-info-soft text-info"
                        )}
                      >
                        {call.direction === "inbound" ? (
                          <ArrowDownLeft className="size-3.5" />
                        ) : (
                          <ArrowUpRight className="size-3.5" />
                        )}
                      </span>
                      <div className="min-w-0">
                        <div className="text-[10px] font-medium capitalize">{call.direction}</div>
                        <div className="truncate font-mono text-[10px] text-subtle-foreground">
                          {call.direction === "inbound" ? call.fromNumber : call.toNumber}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-3 font-mono text-[10px] text-muted-foreground">
                    {call.phoneNumber}
                  </td>
                  <td className="px-3 py-3 text-[10px] text-muted-foreground">
                    {call.agentName ?? "Unassigned"}
                  </td>
                  <td className="px-3 py-3">
                    <div className="max-w-[220px]">
                      <div className="text-[11px]">{call.outcome}</div>
                      {call.voiceStartup && (
                        <div className="text-[10px] text-muted-foreground">
                          {voiceStartupLabel[call.voiceStartup]}
                        </div>
                      )}
                      <div
                        className="truncate text-[9px] text-subtle-foreground"
                        title={call.summary}
                      >
                        {call.summary}
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-3">
                    <Badge variant={callStatusVariant[call.status]} dot>
                      {callStatusLabel[call.status]}
                    </Badge>
                  </td>
                  <td className="px-3 py-3 font-mono text-[10px] text-muted-foreground">
                    {callDuration(call.durationSec)}
                  </td>
                  <td className="px-3 py-3 font-mono text-[10px] text-muted-foreground">
                    {formatCurrency(call.cost)}
                  </td>
                  <td className="px-3 py-3 text-[10px] text-subtle-foreground">
                    {relativeCallTime(call.startedAt)}
                  </td>
                  <td className="px-3 py-3">
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={() => setRecordingCall(call)}
                    >
                      <AudioLines className="size-3.5" /> Manage
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {visibleCalls.length === 0 ? (
          <div className="px-4 py-10 text-center text-xs text-muted-foreground">
            No {callFilter === "all" ? "" : callFilter} calls logged yet.
          </div>
        ) : null}
      </Card>

      <BuyNumberDialog
        open={buyOpen}
        initialProvider={buyProvider}
        onOpenChange={setBuyOpen}
        onBuy={handleBuy}
      />

      <TestCallDialog
        number={testNumber}
        onOpenChange={(open) => !open && setTestNumber(null)}
        onCall={handleTestCall}
      />

      {recordingCall ? (
        <CallRecordingPanel
          call={recordingCall}
          open={recordingCall !== null}
          onOpenChange={(open) => !open && setRecordingCall(null)}
        />
      ) : null}
    </PageShell>
  );
}

function BuyNumberDialog({
  open,
  initialProvider,
  onOpenChange,
  onBuy,
}: {
  open: boolean;
  initialProvider: PhoneNumber["provider"];
  onOpenChange: (open: boolean) => void;
  onBuy: (input: NewPhoneNumber) => Promise<void>;
}) {
  const [country, setCountry] = React.useState<(typeof countryOptions)[number]["value"]>(
    "us"
  );
  const [phoneNumber, setPhoneNumber] = React.useState("");
  const [carrier, setCarrier] = React.useState(carrierValue(initialProvider));
  const [label, setLabel] = React.useState("New number");
  const [submitting, setSubmitting] = React.useState(false);

  React.useEffect(() => {
    if (open) setCarrier(carrierValue(initialProvider));
  }, [open, initialProvider]);

  const provider =
    carrierOptions.find((option) => option.value === carrier)?.provider ?? "Twilio";

  async function submit() {
    const number = phoneNumber.trim();
    const displayLabel = label.trim() || "New number";
    if (!number) {
      toast.error("Enter the phone number or SIP handle you own.");
      return;
    }
    const region =
      countryOptions.find((option) => option.value === country)?.label ?? "Custom";

    setSubmitting(true);
    try {
      await onBuy({
        number,
        label: displayLabel,
        provider,
        region,
        status: "active",
        monthlyCost: monthlyFor(provider),
        ...(provider === "SIP trunk"
          ? {
              sipUri: number.startsWith("sip:") ? number : `sip:${number}`,
              sipUsername: displayLabel.toLowerCase().replace(/[^a-z0-9]+/g, "-"),
            }
          : {}),
      });
      setPhoneNumber("");
      onOpenChange(false);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a phone number</DialogTitle>
          <DialogDescription>
            Register a number you already own with your carrier. Outbound dialing uses the
            configured carrier credentials.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field
            label="Number or SIP URI"
            description="E.164 format for PSTN numbers, or a SIP URI for trunks."
          >
            <Input
              value={phoneNumber}
              onChange={(event) => setPhoneNumber(event.target.value)}
              placeholder="+14155550123"
            />
          </Field>
          <Field label="Country">
            <Select value={country} onValueChange={(value) => setCountry(value as typeof country)}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {countryOptions.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label="Carrier">
            <Select value={carrier} onValueChange={setCarrier}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {carrierOptions.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label="Label">
            <Input
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              placeholder="Front desk"
            />
          </Field>
          <div className="flex items-center gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] text-muted-foreground">
            <Check className="size-3.5 shrink-0 text-success" />
            Numbers can be moved between agents without changing the underlying carrier setup.
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={submitting || !phoneNumber.trim()}
            onClick={() => void submit()}
          >
            {submitting ? "Saving..." : "Add number"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TestCallDialog({
  number,
  onOpenChange,
  onCall,
}: {
  number: PhoneNumber | null;
  onOpenChange: (open: boolean) => void;
  onCall: (number: PhoneNumber, toNumber: string) => Promise<void>;
}) {
  const [toNumber, setToNumber] = React.useState("");
  const [calling, setCalling] = React.useState(false);

  React.useEffect(() => {
    if (!number) setToNumber("");
  }, [number]);

  async function submit() {
    if (!number || !toNumber.trim()) return;
    setCalling(true);
    try {
      await onCall(number, toNumber.trim());
    } finally {
      setCalling(false);
    }
  }

  return (
    <Dialog open={Boolean(number)} onOpenChange={onOpenChange}>
      <DialogContent size="sm">
        <DialogHeader>
          <DialogTitle>Place a test call</DialogTitle>
          <DialogDescription>
            Dial a real number from {number?.number ?? "this line"} using the configured
            carrier.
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
            disabled={calling || !toNumber.trim()}
            onClick={() => void submit()}
          >
            {calling ? "Dialing..." : "Place call"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
