"use client";

import * as React from "react";
import {
  ArrowUpRight,
  Check,
  Code2,
  Filter,
  Plug,
  Plus,
  Search,
  ShieldCheck,
  Webhook,
} from "lucide-react";
import { toast } from "sonner";
import type { Integration } from "@/lib/types";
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
import { Field, Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { integrations as initialIntegrations } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const categories = [
  "All",
  "Telephony",
  "CRM",
  "Messaging",
  "Scheduling",
  "Collaboration",
  "Automation",
  "Developer",
];

const scopes = [
  "Read agent configuration",
  "Write conversation events",
  "Sync contacts and metadata",
];

export function IntegrationsView() {
  const [items, setItems] = React.useState(initialIntegrations);
  const [query, setQuery] = React.useState("");
  const [category, setCategory] = React.useState("All");
  const [selected, setSelected] = React.useState<Integration | null>(null);

  const filtered = items.filter((item) => {
    const matchesCategory = category === "All" || item.category === category;
    const matchesQuery = `${item.name} ${item.description} ${item.category}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesCategory && matchesQuery;
  });

  const availableFiltered = filtered.filter((item) => !item.connected);
  const connectedFiltered = filtered.filter((item) => item.connected);
  const connected = items.filter((item) => item.connected);
  const available = items.filter((item) => !item.connected);

  function setConnected(item: Integration, next: boolean) {
    setItems((current) =>
      current.map((entry) =>
        entry.id === item.id ? { ...entry, connected: next } : entry
      )
    );
    setSelected(null);
    toast.success(next ? `${item.name} connected` : `${item.name} disconnected`, {
      description: next
        ? "You can now use it inside tools, workflows, and agent actions."
        : "Existing agent actions that depend on it will pause.",
    });
  }

  return (
    <PageShell>
      <PageHeader
        title="Integrations"
        description="Connect the tools your business already runs on. Integrations become reusable agent actions."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => toast("API keys live in Settings → API keys")}
            >
              <Code2 className="size-3.5" /> API access
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => toast("Custom integration builder is mocked")}
            >
              <Plus className="size-3.5" /> Custom integration
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Connected", value: connected.length, detail: "active in this workspace" },
          { label: "Available", value: available.length, detail: "one-click connections" },
          { label: "Categories", value: categories.length - 1, detail: "native + developer" },
          { label: "Events · 30d", value: "12.4k", detail: "sent to connected systems" },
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
        <Tabs value={category} onValueChange={setCategory}>
          <TabsList className="h-auto flex-wrap gap-0.5 p-1">
            {categories.map((item) => (
              <TabsTrigger key={item} value={item}>
                {item}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <div className="relative ml-auto min-w-[200px] max-w-[300px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search integrations..."
            className="h-8 pl-8 text-xs"
          />
        </div>
      </div>

      {connected.length > 0 ? (
        <div className="mb-6">
          <div className="mb-2 flex items-center gap-2 text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
            <span className="size-1.5 rounded-full bg-success" /> Connected
          </div>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {connectedFiltered.map((item) => (
              <IntegrationCard
                key={item.id}
                item={item}
                onOpen={() => setSelected(item)}
              />
            ))}
          </div>
        </div>
      ) : null}

      <div>
        <div className="mb-2 flex items-center justify-between">
          <div className="flex items-center gap-2 text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
            <Plug className="size-3" /> Available · {availableFiltered.length}
          </div>
          {category !== "All" || query ? (
            <button
              type="button"
              onClick={() => {
                setCategory("All");
                setQuery("");
              }}
              className="flex items-center gap-1 text-[10px] text-muted-foreground hover:text-foreground"
            >
              <Filter className="size-3" /> Clear filters
            </button>
          ) : null}
        </div>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {availableFiltered.map((item) => (
            <IntegrationCard key={item.id} item={item} onOpen={() => setSelected(item)} />
          ))}
        </div>
        {availableFiltered.length === 0 ? (
          <div className="rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
            <Plug className="mx-auto size-5 text-subtle-foreground" />
            <p className="mt-2 text-xs font-medium">No integrations found</p>
            <p className="mt-1 text-[11px] text-muted-foreground">
              Try a different category, or build a custom integration.
            </p>
          </div>
        ) : null}
      </div>

      <div className="mt-6 grid gap-3 lg:grid-cols-2">
        <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
          <CardContent className="p-5">
            <span className="grid size-8 place-items-center rounded-lg bg-[#f4eeff] text-[#6d3fc0]">
              <Webhook className="size-4" />
            </span>
            <h3 className="mt-3 text-[13px] font-semibold">Build your own action</h3>
            <p className="mt-1 max-w-lg text-[11px] leading-relaxed text-muted-foreground">
              Expose any HTTP endpoint as a typed tool. OneOne generates the schema from a
              sample request and validates arguments before every call.
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Button variant="secondary" size="sm" asChild>
                <a href="/tools">
                  Open Tools <ArrowUpRight className="size-3.5" />
                </a>
              </Button>
              <Button variant="ghost" size="sm" onClick={() => toast("Webhook docs open in the docs site")}>
                Read the docs
              </Button>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="p-5">
            <span className="grid size-8 place-items-center rounded-lg bg-surface-strong text-muted-foreground">
              <ShieldCheck className="size-4" />
            </span>
            <h3 className="mt-3 text-[13px] font-semibold">Secrets stay in the vault</h3>
            <p className="mt-1 max-w-lg text-[11px] leading-relaxed text-muted-foreground">
              OAuth tokens and API keys are encrypted at rest and never appear in transcripts,
              logs, or tool payloads. Rotate credentials without republishing agents.
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => toast("Opened credential vault (mock)")}
              >
                Manage credentials
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>

      <IntegrationDialog
        item={selected}
        onOpenChange={(open) => !open && setSelected(null)}
        onToggle={setConnected}
      />
    </PageShell>
  );
}

function IntegrationCard({
  item,
  onOpen,
}: {
  item: Integration;
  onOpen: () => void;
}) {
  return (
    <Card className="group flex flex-col transition hover:border-border-strong">
      <CardContent className="flex flex-1 flex-col p-4">
        <div className="flex items-start gap-3">
          <span
            className="grid size-9 shrink-0 place-items-center rounded-lg text-[10px] font-bold text-white"
            style={{ backgroundColor: item.color }}
          >
            {item.initials}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <h3 className="truncate text-xs font-semibold">{item.name}</h3>
              {item.connected ? (
                <Badge variant="success" dot>
                  Connected
                </Badge>
              ) : null}
            </div>
            <div className="text-[10px] text-subtle-foreground">{item.category}</div>
          </div>
        </div>
        <p className="mt-2.5 flex-1 text-[11px] leading-relaxed text-muted-foreground">
          {item.description}
        </p>
        <div className="mt-3 flex items-center justify-between border-t border-border pt-3">
          <span className="text-[10px] text-subtle-foreground">
            {item.connected ? "Used by 2 agents" : "Not connected"}
          </span>
          <Button
            variant={item.connected ? "ghost" : "secondary"}
            size="xs"
            onClick={onOpen}
          >
            {item.connected ? "Manage" : "Connect"}
            <ArrowUpRight className="size-3" />
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function IntegrationDialog({
  item,
  onOpenChange,
  onToggle,
}: {
  item: Integration | null;
  onOpenChange: (open: boolean) => void;
  onToggle: (item: Integration, connected: boolean) => void;
}) {
  return (
    <Dialog open={Boolean(item)} onOpenChange={onOpenChange}>
      <DialogContent>
        {item ? (
          <>
            <DialogHeader>
              <div className="flex items-center gap-3">
                <span
                  className="grid size-10 place-items-center rounded-lg text-[11px] font-bold text-white"
                  style={{ backgroundColor: item.color }}
                >
                  {item.initials}
                </span>
                <div>
                  <DialogTitle>{item.connected ? `Manage ${item.name}` : `Connect ${item.name}`}</DialogTitle>
                  <DialogDescription>{item.category} integration</DialogDescription>
                </div>
              </div>
            </DialogHeader>
            <DialogBody className="space-y-3">
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                {item.description}
              </p>
              <div className="space-y-2 rounded-lg border border-border bg-surface-subtle p-3">
                <div className="text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
                  Requested permissions
                </div>
                {scopes.map((scope) => (
                  <div key={scope} className="flex items-center gap-2 text-[11px]">
                    <Check className="size-3 text-success" /> {scope}
                  </div>
                ))}
              </div>
              {!item.connected ? (
                <Field label="Connection name">
                  <Input placeholder={`${item.name} · production`} />
                </Field>
              ) : (
                <div className="flex items-center gap-2 rounded-lg border border-border px-3 py-2.5 text-[10px] text-muted-foreground">
                  <ShieldCheck className="size-3.5 shrink-0 text-success" />
                  Credentials verified · last synced 4 minutes ago
                </div>
              )}
            </DialogBody>
            <DialogFooter>
              {item.connected ? (
                <>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="mr-auto text-danger"
                    onClick={() => onToggle(item, false)}
                  >
                    Disconnect
                  </Button>
                  <Button variant="secondary" size="sm" onClick={() => onToggle(item, true)}>
                    Save changes
                  </Button>
                </>
              ) : (
                <>
                  <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
                    Cancel
                  </Button>
                  <Button variant="primary" size="sm" onClick={() => onToggle(item, true)}>
                    Authorize & connect
                  </Button>
                </>
              )}
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
