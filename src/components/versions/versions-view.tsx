"use client";

import * as React from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  Check,
  CircleDot,
  GitBranch,
  GitCommitHorizontal,
  History,
  Loader2,
  Plus,
  RotateCcw,
  Rocket,
} from "lucide-react";
import { toast } from "sonner";
import type { Version } from "@/lib/types";
import {
  createAgentVersion,
  listAgentVersions,
  restoreAgentVersion,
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
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field, Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { PublicationPanel } from "./publication-panel";

function snapshotValue(snapshot: Record<string, unknown>, key: string): string {
  const value = snapshot[key];
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length ? value.join(", ") : "—";
  return String(value);
}

function formatDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function VersionsView({
  agentId,
  agentName,
}: {
  agentId: string;
  agentName: string;
}) {
  const [versions, setVersions] = React.useState<Version[]>([]);
  const [selectedId, setSelectedId] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [restoring, setRestoring] = React.useState(false);
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [label, setLabel] = React.useState("");
  const [creating, setCreating] = React.useState(false);

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      const next = await listAgentVersions(agentId);
      setVersions(next);
      setSelectedId((current) =>
        current && next.some((version) => version.id === current)
          ? current
          : (next[0]?.id ?? null)
      );
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load versions.");
    } finally {
      setLoading(false);
    }
  }, [agentId]);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const selected = versions.find((version) => version.id === selectedId) ?? versions[0] ?? null;

  async function snapshotNow() {
    setCreating(true);
    try {
      await createAgentVersion(agentId, label.trim() || "Manual snapshot");
      setDialogOpen(false);
      setLabel("");
      toast.success("Snapshot saved");
      await refresh();
    } catch (cause) {
      toast.error("Could not save snapshot", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setCreating(false);
    }
  }

  async function restore(version: Version) {
    setRestoring(true);
    try {
      await restoreAgentVersion(agentId, version.id);
      toast.success(`Restored v${version.version}`);
      await refresh();
    } catch (cause) {
      toast.error("Could not restore version", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setRestoring(false);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Version Control"
        description="Manage draft snapshots and publish immutable configurations for live sessions."
        actions={
          <Button variant="primary" size="sm" onClick={() => setDialogOpen(true)}>
            <Plus className="size-3.5" /> Save snapshot
          </Button>
        }
      />

      <PublicationPanel agentId={agentId} />
      <div className="mb-5 flex flex-wrap items-center gap-3 rounded-xl border border-border bg-surface px-4 py-3">
        <span className="grid size-8 place-items-center rounded-lg bg-surface-strong">
          <GitBranch className="size-4 text-muted-foreground" />
        </span>
        <div>
          <div className="flex items-center gap-2 text-xs font-medium">
            main
            <Badge variant={versions.length ? "success" : "neutral"} dot>
              {versions.length ? `${versions.length} snapshots` : "No snapshots"}
            </Badge>
          </div>
          <div className="text-[10px] text-muted-foreground">
            {agentName} · {versions[0] ? `latest is v${versions[0].version}` : "not versioned yet"}
          </div>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <Button variant="secondary" size="sm" asChild>
            <a href={`/agents/${agentId}/settings`}>
              Deployment settings <ArrowUpRight className="size-3" />
            </a>
          </Button>
        </div>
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

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Loading versions...
        </div>
      ) : versions.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border-strong bg-surface-subtle/40 p-10 text-center">
          <GitCommitHorizontal className="mx-auto size-5 text-subtle-foreground" />
          <p className="mt-2 text-xs font-medium">No snapshots yet</p>
          <p className="mt-1 text-[11px] text-muted-foreground">
            Snapshots are recorded automatically when the agent changes. You can also save one
            manually.
          </p>
        </div>
      ) : (
        <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
          <Card>
            <CardHeader className="pb-2">
              <div>
                <CardTitle>Version history</CardTitle>
                <CardDescription>Every change is saved as an immutable snapshot.</CardDescription>
              </div>
              <Badge variant="outline">{versions.length} versions</Badge>
            </CardHeader>
            <CardContent className="pt-2">
              <div className="relative">
                <div className="absolute bottom-4 left-[15px] top-4 w-px bg-border" />
                <div className="space-y-1">
                  {versions.map((version, index) => {
                    const active = version.id === selected?.id;
                    return (
                      <button
                        key={version.id}
                        type="button"
                        onClick={() => setSelectedId(version.id)}
                        className={cn(
                          "relative flex w-full items-start gap-3 rounded-lg px-2 py-3 text-left transition",
                          active ? "bg-surface-subtle" : "hover:bg-surface-subtle/60"
                        )}
                      >
                        <span
                          className={cn(
                            "relative z-10 mt-0.5 grid size-6 shrink-0 place-items-center rounded-full border bg-surface",
                            index === 0
                              ? "border-success text-success"
                              : "border-border text-subtle-foreground"
                          )}
                        >
                          {index === 0 ? (
                            <Check className="size-3" />
                          ) : (
                            <CircleDot className="size-3" />
                          )}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="flex flex-wrap items-center gap-2">
                            <span className="text-xs font-semibold">
                              v{version.version} · {version.label || "Snapshot"}
                            </span>
                            {index === 0 ? (
                              <Badge variant="success" dot>
                                latest
                              </Badge>
                            ) : null}
                          </span>
                          <span className="mt-1 block text-[10px] text-muted-foreground">
                            {snapshotValue(version.snapshot, "llm_model")} ·{" "}
                            {snapshotValue(version.snapshot, "voice_id")} ·{" "}
                            {snapshotValue(version.snapshot, "status")}
                          </span>
                          <span className="mt-1 block text-[9px] text-subtle-foreground">
                            {version.createdBy || "system"} · {formatDate(version.createdAt)}
                          </span>
                        </span>
                        <span className="text-[10px] text-subtle-foreground">View</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </CardContent>
          </Card>

          <div className="space-y-5">
            {selected ? (
              <Card>
                <CardHeader className="pb-3">
                  <div>
                    <CardTitle>v{selected.version} details</CardTitle>
                    <CardDescription>{selected.label || "Snapshot"}</CardDescription>
                  </div>
                  <History className="size-4 text-muted-foreground" />
                </CardHeader>
                <CardContent className="space-y-3">
                  <div className="divide-y divide-border rounded-lg border border-border">
                    {[
                      ["Version", `v${selected.version}`],
                      ["Label", selected.label || "—"],
                      ["Model", snapshotValue(selected.snapshot, "llm_model")],
                      ["Voice", snapshotValue(selected.snapshot, "voice_id")],
                      ["Language", snapshotValue(selected.snapshot, "language")],
                      ["Temperature", snapshotValue(selected.snapshot, "temperature")],
                      ["Status", snapshotValue(selected.snapshot, "status")],
                      ["Created by", selected.createdBy || "system"],
                      ["Created", formatDate(selected.createdAt)],
                    ].map(([label, value]) => (
                      <div
                        key={label}
                        className="flex items-center justify-between gap-3 px-3 py-2"
                      >
                        <span className="text-[10px] text-muted-foreground">{label}</span>
                        <span className="truncate font-mono text-[10px]">{value}</span>
                      </div>
                    ))}
                  </div>
                  <div className="flex gap-2 border-t border-border pt-3">
                    <Button
                      variant="secondary"
                      size="sm"
                      className="flex-1"
                      disabled={restoring}
                      onClick={() => void restore(selected)}
                    >
                      {restoring ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <RotateCcw className="size-3.5" />
                      )}
                      Restore
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ) : null}

            <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
              <CardContent className="p-4">
                <div className="flex items-center gap-2 text-xs font-medium">
                  <Rocket className="size-3.5 text-[#6d4aff]" /> Voice-native versioning
                </div>
                <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                  Prompts, tools, workflow JSON, and voice settings are versioned together so a
                  restore returns the agent to a known-good configuration.
                </p>
              </CardContent>
            </Card>
          </div>
        </div>
      )}

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent size="sm">
          <DialogHeader>
            <DialogTitle>Save a snapshot</DialogTitle>
          </DialogHeader>
          <DialogBody className="space-y-3">
            <Field label="Label" description="Optional note describing this snapshot.">
              <Input
                value={label}
                onChange={(event) => setLabel(event.target.value)}
                placeholder="Before prompt rewrite"
              />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setDialogOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => void snapshotNow()}
              disabled={creating}
            >
              {creating ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Save snapshot
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
