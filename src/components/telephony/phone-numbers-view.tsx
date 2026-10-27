"use client";

import * as React from "react";
import {
  ArrowUpRight,
  Check,
  Copy,
  MoreHorizontal,
  Phone,
  PhoneCall,
  Plus,
  Radio,
  Search,
  Trash2,
  Wifi,
} from "lucide-react";
import { toast } from "sonner";
import type { PhoneNumber } from "@/lib/types";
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
import { agents, phoneNumbers as initialNumbers } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const providerStyles: Record<string, string> = {
  Twilio: "bg-[#fdf0ef] text-[#b23b34]",
  Telnyx: "bg-[#eef7ef] text-[#237a43]",
  "SIP trunk": "bg-[#eef3ff] text-[#2d5bb8]",
};

export function PhoneNumbersView() {
  const [numbers, setNumbers] = React.useState(initialNumbers);
  const [buyOpen, setBuyOpen] = React.useState(false);
  const [query, setQuery] = React.useState("");

  const filtered = numbers.filter((number) =>
    `${number.number} ${number.label} ${number.provider} ${number.region}`
      .toLowerCase()
      .includes(query.toLowerCase())
  );
  const active = numbers.filter((number) => number.status === "active").length;
  const inbound = numbers.reduce((sum, number) => sum + number.inbound, 0);

  return (
    <PageShell>
      <PageHeader
        title="Phone Numbers"
        description="Bring your own numbers or buy new ones, then attach them to agents."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => toast("SIP trunk setup lands in the telephony module")}
            >
              <Radio className="size-3.5" /> Connect SIP
            </Button>
            <Button variant="primary" size="sm" onClick={() => setBuyOpen(true)}>
              <Plus className="size-3.5" /> Buy number
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Numbers", value: numbers.length, detail: "4 providers" },
          { label: "Active", value: active, detail: "routing calls now" },
          { label: "Inbound calls", value: inbound, detail: "last 7 days" },
          { label: "Avg. connect", value: "1.4s", detail: "carrier to agent" },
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
                      onValueChange={(value) => {
                        setNumbers((current) =>
                          current.map((item) =>
                            item.id === number.id
                              ? {
                                  ...item,
                                  agentId: value === "unassigned" ? null : value,
                                }
                              : item
                          )
                        );
                        toast.success(
                          value === "unassigned"
                            ? "Number unassigned"
                            : `Number attached to ${
                                agents.find((agent) => agent.id === value)?.name
                              }`
                        );
                      }}
                    >
                      <SelectTrigger className="h-8 w-[190px] text-[11px]">
                        <SelectValue placeholder="Unassigned" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="unassigned">Unassigned</SelectItem>
                        {agents.map((agent) => (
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
                        <DropdownMenuItem
                          onSelect={() => toast.success("Test call placed (mock)")}
                        >
                          <PhoneCall className="size-3.5" /> Test call
                        </DropdownMenuItem>
                        <DropdownMenuItem
                          onSelect={() => {
                            if (navigator.clipboard)
                              navigator.clipboard.writeText(number.number);
                            toast.success("Number copied");
                          }}
                        >
                          <Copy className="size-3.5" /> Copy number
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          destructive
                          onSelect={() => toast("Release is disabled in the prototype")}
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
        {[
          {
            title: "Twilio",
            description: "Buy local and toll-free numbers in 100+ countries. SMS included.",
            status: "Connected",
            icon: Phone,
            tone: "bg-[#fdf0ef] text-[#b23b34]",
          },
          {
            title: "Telnyx",
            description: "Low-latency SIP and programmable voice with competitive rates.",
            status: "Connected",
            icon: Wifi,
            tone: "bg-[#eef7ef] text-[#237a43]",
          },
          {
            title: "SIP trunk",
            description: "Point your existing PBX at the Pipecat media edge.",
            status: "Connected",
            icon: Radio,
            tone: "bg-[#eef3ff] text-[#2d5bb8]",
          },
        ].map((provider) => {
          const Icon = provider.icon;
          return (
            <Card key={provider.title}>
              <CardContent className="flex items-start gap-3 p-4">
                <span className={cn("grid size-9 shrink-0 place-items-center rounded-lg", provider.tone)}>
                  <Icon className="size-4" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <h3 className="text-xs font-semibold">{provider.title}</h3>
                    <Badge variant="success" dot>
                      {provider.status}
                    </Badge>
                  </div>
                  <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                    {provider.description}
                  </p>
                  <Button variant="ghost" size="xs" className="mt-2 px-0">
                    Manage <ArrowUpRight className="size-3" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          );
        })}
      </div>

      <BuyNumberDialog
        open={buyOpen}
        onOpenChange={setBuyOpen}
        onBuy={(number) => {
          setNumbers((current) => [number, ...current]);
          toast.success(`${number.number} provisioned`, {
            description: "Mock purchase · carrier provisioning lands in the telephony module.",
          });
        }}
      />
    </PageShell>
  );
}

function BuyNumberDialog({
  open,
  onOpenChange,
  onBuy,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onBuy: (number: PhoneNumber) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Buy a phone number</DialogTitle>
          <DialogDescription>
            Numbers are provisioned through your connected carrier. Billing starts after
            activation.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Country">
            <Select defaultValue="us">
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="us">United States</SelectItem>
                <SelectItem value="uk">United Kingdom</SelectItem>
                <SelectItem value="ca">Canada</SelectItem>
                <SelectItem value="au">Australia</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Area code or city">
            <Input placeholder="San Francisco (415)" />
          </Field>
          <Field label="Carrier">
            <Select defaultValue="twilio">
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="twilio">Twilio · $1.15/mo</SelectItem>
                <SelectItem value="telnyx">Telnyx · $1.00/mo</SelectItem>
                <SelectItem value="sip">SIP trunk · bring your own</SelectItem>
              </SelectContent>
            </Select>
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
            onClick={() => {
              onBuy({
                id: `pn_${Date.now()}`,
                number: "+1 (415) 555-0174",
                label: "New number",
                provider: "Twilio",
                region: "San Francisco, US",
                agentId: null,
                status: "provisioning",
                inbound: 0,
                monthly: "$1.15 / mo",
              });
              onOpenChange(false);
            }}
          >
            Buy number
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
