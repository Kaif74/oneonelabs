"use client";

import * as React from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Code2,
  Loader2,
  Plug,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  Webhook,
} from "lucide-react";
import { toast } from "sonner";
import type { Integration } from "@/lib/types";
import {
  createIntegration,
  deleteIntegration,
  listIntegrations,
  syncIntegration,
  testIntegration,
  updateIntegration,
} from "@/lib/oneone-api";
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
import { Field, Input, Textarea } from "@/components/ui/input";

function parseCredentials(value: string): Record<string, string> {
  const credentials: Record<string, string> = {};
  for (const line of value.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || !trimmed.includes("=")) continue;
    const index = trimmed.indexOf("=");
    const key = trimmed.slice(0, index).trim();
    const secret = trimmed.slice(index + 1).trim();
    if (key) credentials[key] = secret;
  }
  return credentials;
}

function statusVariant(status: Integration["status"]): "success" | "warning" | "danger" {
  if (status === "connected") return "success";
  if (status === "error") return "danger";
  return "warning";
}

function formatDate(value: string | null): string {
  if (!value) return "Never";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

interface LastSyncSummary {
  provider: string;
  ok: boolean;
  summary: string;
  counts: Record<string, number>;
  durationMs: number;
  error: string | null;
  finishedAt: string;
}

function readLastSync(config: Record<string, unknown>): LastSyncSummary | null {
  const raw = config.last_sync;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = raw as Record<string, unknown>;
  const counts: Record<string, number> = {};
  if (
    value.counts &&
    typeof value.counts === "object" &&
    !Array.isArray(value.counts)
  ) {
    for (const [key, count] of Object.entries(
      value.counts as Record<string, unknown>
    )) {
      if (typeof count === "number") counts[key] = count;
    }
  }
  return {
    provider: typeof value.provider === "string" ? value.provider : "",
    ok: value.ok === true,
    summary: typeof value.summary === "string" ? value.summary : "",
    counts,
    durationMs: typeof value.duration_ms === "number" ? value.duration_ms : 0,
    error: typeof value.error === "string" ? value.error : null,
    finishedAt: typeof value.finished_at === "string" ? value.finished_at : "",
  };
}

type IntegrationAction = "test" | "sync" | "disconnect" | "delete";

export function IntegrationsView({ canManage }: { canManage: boolean }) {
  const [items, setItems] = React.useState<Integration[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [query, setQuery] = React.useState("");
  const [selected, setSelected] = React.useState<Integration | null>(null);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [form, setForm] = React.useState({
    provider: "",
    name: "",
    config: "",
    credentials: "",
  });
  const [saving, setSaving] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const [busyAction, setBusyAction] = React.useState<IntegrationAction | null>(
    null
  );

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      setItems(await listIntegrations());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load integrations.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const filtered = items.filter((item) =>
    `${item.name} ${item.provider} ${item.status}`
      .toLowerCase()
      .includes(query.toLowerCase())
  );
  const connected = filtered.filter((item) => item.status === "connected");
  const other = filtered.filter((item) => item.status !== "connected");

  async function submitCreate() {
    if (!canManage) return;
    if (!form.provider.trim() || !form.name.trim()) {
      toast.error("Provider and name are required.");
      return;
    }
    setSaving(true);
    try {
      let config: Record<string, unknown> = {};
      if (form.config.trim()) {
        try {
          config = JSON.parse(form.config) as Record<string, unknown>;
        } catch {
          toast.error("Config must be valid JSON.");
          setSaving(false);
          return;
        }
      }
      await createIntegration({
        provider: form.provider.trim(),
        name: form.name.trim(),
        config,
        credentials: parseCredentials(form.credentials),
      });
      toast.success("Integration saved");
      setCreateOpen(false);
      setForm({ provider: "", name: "", config: "", credentials: "" });
      await refresh();
    } catch (cause) {
      toast.error("Could not save integration", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function testConnection(item: Integration) {
    if (!canManage || item.readiness?.ready !== true || busyId !== null) return;
    setBusyId(item.id);
    setBusyAction("test");
    try {
      const result = await testIntegration(item.id);
      setItems((current) =>
        current.map((entry) =>
          entry.id === item.id ? result.integration : entry
        )
      );
      setSelected(result.integration);
      if (result.ok) {
        toast.success(`${item.name} connected`, { description: result.detail });
      } else {
        toast.error(`${item.name} could not connect`, {
          description: result.detail,
        });
      }
    } catch (cause) {
      toast.error("Could not test the integration", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
      setBusyAction(null);
    }
  }

  async function syncNow(item: Integration) {
    if (!canManage || item.readiness?.ready !== true || busyId !== null) return;
    setBusyId(item.id);
    setBusyAction("sync");
    try {
      const result = await syncIntegration(item.id);
      setItems((current) =>
        current.map((entry) =>
          entry.id === item.id ? result.integration : entry
        )
      );
      setSelected(result.integration);
      if (result.sync.ok) {
        toast.success(`${item.name} synced`, {
          description: result.sync.summary,
        });
      } else {
        toast.error(`${item.name} sync failed`, {
          description: result.sync.error ?? "The provider rejected the sync request.",
        });
      }
    } catch (cause) {
      toast.error("Could not sync the integration", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
      setBusyAction(null);
    }
  }

  async function disconnect(item: Integration) {
    if (!canManage || busyId !== null) return;
    setBusyId(item.id);
    setBusyAction("disconnect");
    try {
      const updated = await updateIntegration(item.id, { status: "disconnected" });
      setItems((current) =>
        current.map((entry) => (entry.id === item.id ? updated : entry))
      );
      setSelected(updated);
      toast.success(`${item.name} disconnected`);
    } catch (cause) {
      toast.error("Could not disconnect the integration", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
      setBusyAction(null);
    }
  }

  async function remove(item: Integration) {
    if (!canManage || busyId !== null) return;
    setBusyId(item.id);
    setBusyAction("delete");
    try {
      await deleteIntegration(item.id);
      setItems((current) => current.filter((entry) => entry.id !== item.id));
      setSelected(null);
      toast.success("Integration deleted");
    } catch (cause) {
      toast.error("Could not delete integration", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
      setBusyAction(null);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Integrations"
        description="Connect the tools your business already runs on. Credentials are encrypted at rest."
        actions={
          <>
            <Button variant="secondary" size="sm" asChild>
              <a href="/settings">
                <Code2 className="size-3.5" /> API access
              </a>
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={!canManage}
              onClick={() => setCreateOpen(true)}
            >
              <Plus className="size-3.5" /> New integration
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Total", value: items.length, detail: "configured connections" },
          { label: "Connected", value: items.filter((item) => item.status === "connected").length, detail: "active in this workspace" },
          { label: "Errors", value: items.filter((item) => item.status === "error").length, detail: "need attention" },
          { label: "With credentials", value: items.filter((item) => item.hasCredentials).length, detail: "encrypted at rest" },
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

      {error ? (
        <div className="mb-4 flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
          <span className="flex items-center gap-2">
            <AlertTriangle className="size-3.5" /> {error}
          </span>
          <Button variant="secondary" size="xs" onClick={() => void refresh()}>
            Retry
          </Button>
        </div>
      ) : null}

      <div className="mb-4 flex flex-wrap items-center gap-2">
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

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Loading integrations...
        </div>
      ) : (
        <>
          {connected.length > 0 ? (
            <div className="mb-6">
              <div className="mb-2 flex items-center gap-2 text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
                <span className="size-1.5 rounded-full bg-success" /> Connected
              </div>
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {connected.map((item) => (
                  <IntegrationCard key={item.id} item={item} onOpen={() => setSelected(item)} />
                ))}
              </div>
            </div>
          ) : null}

          <div>
            <div className="mb-2 flex items-center gap-2 text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
              <Plug className="size-3" /> Other · {other.length}
            </div>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {other.map((item) => (
                <IntegrationCard key={item.id} item={item} onOpen={() => setSelected(item)} />
              ))}
            </div>
            {filtered.length === 0 ? (
              <div className="rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
                <Plug className="mx-auto size-5 text-subtle-foreground" />
                <p className="mt-2 text-xs font-medium">No integrations found</p>
                <p className="mt-1 text-[11px] text-muted-foreground">
                  Add a provider and its credentials, then run the connection test.
                </p>
              </div>
            ) : null}
          </div>
        </>
      )}

      <div className="mt-6 grid gap-3 lg:grid-cols-2">
        <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
          <CardContent className="p-5">
            <span className="grid size-8 place-items-center rounded-lg bg-[#f4eeff] text-[#6d3fc0]">
              <Webhook className="size-4" />
            </span>
            <h3 className="mt-3 text-[13px] font-semibold">Build your own action</h3>
            <p className="mt-1 max-w-lg text-[11px] leading-relaxed text-muted-foreground">
              Expose any HTTP endpoint as a typed tool. OneOne validates arguments before every
              call.
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Button variant="secondary" size="sm" asChild>
                <a href="/tools">
                  Open Tools <ArrowUpRight className="size-3.5" />
                </a>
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
              Credentials are encrypted with the workspace secret key and never appear in
              transcripts, logs, or tool payloads.
            </p>
          </CardContent>
        </Card>
      </div>

      <IntegrationDialog
        item={selected}
        canManage={canManage}
        busy={Boolean(busyId)}
        busyAction={busyAction}
        onOpenChange={(open) => !open && setSelected(null)}
        onTest={(item) => void testConnection(item)}
        onSync={(item) => void syncNow(item)}
        onDisconnect={(item) => void disconnect(item)}
        onDelete={(item) => void remove(item)}
      />

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>New integration</DialogTitle>
            <DialogDescription>
              Add a provider and optional credentials. Credentials are encrypted at rest.
            </DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-3">
            <Field label="Provider" description="e.g. salesforce, hubspot, twilio">
              <Input
                value={form.provider}
                onChange={(event) =>
                  setForm((current) => ({ ...current, provider: event.target.value }))
                }
                placeholder="salesforce"
              />
            </Field>
            <Field label="Display name">
              <Input
                value={form.name}
                onChange={(event) =>
                  setForm((current) => ({ ...current, name: event.target.value }))
                }
                placeholder="Salesforce production"
              />
            </Field>
            <Field label="Config" description="Optional public JSON. Put secrets under Credentials.">
              <Textarea
                value={form.config}
                onChange={(event) =>
                  setForm((current) => ({ ...current, config: event.target.value }))
                }
                placeholder='{"instance_url": "https://example.my.salesforce.com"}'
                className="min-h-20 font-mono text-[11px]"
              />
            </Field>
            <Field label="Credentials" description="One KEY=value per line.">
              <Textarea
                value={form.credentials}
                onChange={(event) =>
                  setForm((current) => ({ ...current, credentials: event.target.value }))
                }
                placeholder={"client_id=...\nclient_secret=..."}
                className="min-h-20 font-mono text-[11px]"
              />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setCreateOpen(false)}>
              Cancel
            </Button>
            <Button variant="primary" size="sm" onClick={() => void submitCreate()} disabled={saving}>
              {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Save integration
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}

function IntegrationCard({ item, onOpen }: { item: Integration; onOpen: () => void }) {
  return (
    <Card className="group flex flex-col transition hover:border-border-strong">
      <CardContent className="flex flex-1 flex-col p-4">
        <div className="flex items-start gap-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-strong text-[10px] font-bold uppercase text-muted-foreground">
            {item.provider.slice(0, 2)}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <h3 className="truncate text-xs font-semibold">{item.name}</h3>
              <Badge variant={statusVariant(item.status)} dot>
                {item.status}
              </Badge>
            </div>
            <div className="text-[10px] text-subtle-foreground">{item.provider}</div>
          </div>
        </div>
        <p className="mt-2.5 flex-1 text-[11px] leading-relaxed text-muted-foreground">
          {item.hasCredentials
            ? "Credentials stored. Last verified " + formatDate(item.lastSyncedAt) + "."
            : "No credentials stored yet."}
        </p>
        <div className="mt-3 flex items-center justify-between border-t border-border pt-3">
          <span className="text-[10px] text-subtle-foreground">
            Updated {formatDate(item.updatedAt)}
          </span>
          <Button
            variant={item.status === "connected" ? "ghost" : "secondary"}
            size="xs"
            onClick={onOpen}
          >
            {item.status === "connected" ? "Manage" : "Configure"}
            <ArrowUpRight className="size-3" />
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function IntegrationDialog({
  item,
  canManage,
  busy,
  busyAction,
  onOpenChange,
  onTest,
  onSync,
  onDisconnect,
  onDelete,
}: {
  item: Integration | null;
  canManage: boolean;
  busy: boolean;
  busyAction: IntegrationAction | null;
  onOpenChange: (open: boolean) => void;
  onTest: (item: Integration) => void;
  onSync: (item: Integration) => void;
  onDisconnect: (item: Integration) => void;
  onDelete: (item: Integration) => void;
}) {
  const lastSync = item ? readLastSync(item.config) : null;
  const canRun = canManage && item?.readiness?.ready === true;
  const readinessMessage = !canManage
    ? "Your role can view integrations but can’t test or sync them."
    : item?.readiness?.ready === true
      ? null
      : item?.readiness?.reason ?? "Connection readiness is unavailable. Reload before retrying.";
  const readinessId = React.useId();
  return (
    <Dialog open={Boolean(item)} onOpenChange={onOpenChange}>
      <DialogContent>
        {item ? (
          <>
            <DialogHeader>
              <div className="flex items-center gap-3">
                <span className="grid size-10 place-items-center rounded-lg bg-surface-strong text-[11px] font-bold uppercase text-muted-foreground">
                  {item.provider.slice(0, 2)}
                </span>
                <div>
                  <DialogTitle>{item.name}</DialogTitle>
                  <DialogDescription>{item.provider} integration</DialogDescription>
                </div>
              </div>
            </DialogHeader>
            <DialogBody className="space-y-3">
              <div className="divide-y divide-border rounded-lg border border-border">
                <div className="flex items-center justify-between gap-3 px-3 py-2">
                  <span className="text-[10px] text-muted-foreground">Status</span>
                  <Badge variant={statusVariant(item.status)} dot>
                    {item.status}
                  </Badge>
                </div>
                <div className="flex items-center justify-between gap-3 px-3 py-2">
                  <span className="text-[10px] text-muted-foreground">Credentials</span>
                  <span className="text-[11px]">
                    {item.hasCredentials
                      ? "Stored (encrypted)"
                      : item.readiness?.ready
                        ? "Not required"
                        : "Not configured"}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-3 px-3 py-2">
                  <span className="text-[10px] text-muted-foreground">Last verified</span>
                  <span className="text-[11px]">{formatDate(item.lastSyncedAt)}</span>
                </div>
                <div className="flex items-center justify-between gap-3 px-3 py-2">
                  <span className="text-[10px] text-muted-foreground">Last sync</span>
                  <span className="text-[11px]">
                    {lastSync
                      ? `${formatDate(lastSync.finishedAt)} · ${lastSync.ok ? "ok" : "failed"}`
                      : "Never"}
                  </span>
                </div>
              </div>
              {readinessMessage ? (
                <p id={readinessId} className="text-xs text-muted-foreground">
                  {readinessMessage}
                </p>
              ) : null}
              <div className="rounded-lg border border-border bg-surface-subtle p-3">
                <div className="flex items-center justify-between gap-3">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                    Sync result
                  </span>
                  {lastSync ? (
                    <Badge variant={lastSync.ok ? "success" : "danger"} dot>
                      {lastSync.ok ? "ok" : "failed"}
                    </Badge>
                  ) : null}
                </div>
                {lastSync ? (
                  <>
                    <p
                      className={`mt-1.5 text-[11px] leading-relaxed ${
                        lastSync.ok ? "text-muted-foreground" : "text-danger"
                      }`}
                    >
                      {lastSync.ok
                        ? lastSync.summary
                        : lastSync.error ?? "Sync failed."}
                    </p>
                    <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-subtle-foreground">
                      <span>{lastSync.durationMs} ms</span>
                      <span>{formatDate(lastSync.finishedAt)}</span>
                      {Object.entries(lastSync.counts).map(([key, value]) => (
                        <span key={key}>
                          {key}: {value}
                        </span>
                      ))}
                    </div>
                  </>
                ) : (
                  <p className="mt-1.5 text-[11px] text-muted-foreground">
                    No data sync has run yet.
                  </p>
                )}
              </div>
              <div>
                <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                  Config
                </div>
                <pre className="max-h-40 overflow-auto rounded-lg border border-border bg-surface-subtle p-3 text-[10px] leading-relaxed text-muted-foreground">
                  {JSON.stringify(item.config, null, 2)}
                </pre>
              </div>
            </DialogBody>
            <DialogFooter className="flex-wrap">
              <Button
                variant="ghost"
                size="sm"
                className="mr-auto text-danger"
                disabled={busy || !canManage}
                onClick={() => onDelete(item)}
              >
                <Trash2 className="size-3.5" /> Delete
              </Button>
              {item.status === "connected" ? (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={busy || !canManage}
                  onClick={() => onDisconnect(item)}
                >
                  Disconnect
                </Button>
              ) : null}
              <Button
                variant="secondary"
                size="sm"
                disabled={busy || !canRun}
                aria-describedby={readinessMessage ? readinessId : undefined}
                onClick={() => onSync(item)}
              >
                {busyAction === "sync" ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="size-3.5" />
                )}
                Sync now
              </Button>
              <Button
                variant="primary"
                size="sm"
                disabled={busy || !canRun}
                aria-describedby={readinessMessage ? readinessId : undefined}
                onClick={() => onTest(item)}
              >
                {busyAction === "test" ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : null}
                Test connection
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
