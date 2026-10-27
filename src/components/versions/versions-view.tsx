"use client";

import * as React from "react";
import {
  ArrowUpRight,
  Check,
  CircleDot,
  GitBranch,
  GitCommitHorizontal,
  History,
  RotateCcw,
  Rocket,
} from "lucide-react";
import { toast } from "sonner";
import type { Version } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { versions } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const statusVariant: Record<
  Version["status"],
  "success" | "warning" | "neutral"
> = {
  published: "success",
  draft: "warning",
  archived: "neutral",
};

export function VersionsView({ agentId, agentName }: { agentId?: string; agentName: string }) {
  const [selectedId, setSelectedId] = React.useState(versions[0].id);
  const selected = versions.find((version) => version.id === selectedId) ?? versions[0];

  return (
    <PageShell>
      <PageHeader
        title="Version Control"
        description="Draft changes safely, publish atomically, and roll back in one click."
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => toast("Compare view is scaffolded for the backend milestone")}
            >
              <GitCommitHorizontal className="size-3.5" /> Compare
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => toast.success("v12 published to production")}
            >
              <Rocket className="size-3.5" /> Publish draft
            </Button>
          </>
        }
      />

      <div className="mb-5 flex flex-wrap items-center gap-3 rounded-xl border border-border bg-surface px-4 py-3">
        <span className="grid size-8 place-items-center rounded-lg bg-surface-strong">
          <GitBranch className="size-4 text-muted-foreground" />
        </span>
        <div>
          <div className="flex items-center gap-2 text-xs font-medium">
            main
            <Badge variant="success" dot>
              Live
            </Badge>
          </div>
          <div className="text-[10px] text-muted-foreground">
            {agentName} · production points at v11
          </div>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => toast("Branch creation lands with the versions module")}
          >
            <GitBranch className="size-3.5" /> New branch
          </Button>
          <Button variant="secondary" size="sm" asChild>
            <a href={`/agents/${agentId ?? "hotel-reservation-agent"}/settings`}>
              Deployment settings <ArrowUpRight className="size-3" />
            </a>
          </Button>
        </div>
      </div>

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
                {versions.map((version) => {
                  const active = version.id === selectedId;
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
                          version.status === "published"
                            ? "border-success text-success"
                            : version.status === "draft"
                              ? "border-warning text-warning"
                              : "border-border text-subtle-foreground"
                        )}
                      >
                        {version.status === "published" ? (
                          <Check className="size-3" />
                        ) : (
                          <CircleDot className="size-3" />
                        )}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold">{version.label}</span>
                          <Badge variant={statusVariant[version.status]} dot>
                            {version.status}
                          </Badge>
                          <span className="font-mono text-[9px] text-subtle-foreground">
                            {version.branch}
                          </span>
                        </span>
                        <span className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5">
                          {version.changes.map((change) => (
                            <span key={change} className="text-[10px] text-muted-foreground">
                              · {change}
                            </span>
                          ))}
                        </span>
                        <span className="mt-1 block text-[9px] text-subtle-foreground">
                          {version.author} · {version.createdAt}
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
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>{selected.label} details</CardTitle>
                <CardDescription>
                  {selected.status === "draft" ? "Draft snapshot" : "Published snapshot"}
                </CardDescription>
              </div>
              <History className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="divide-y divide-border rounded-lg border border-border">
                {[
                  ["Version", selected.label],
                  ["Branch", selected.branch],
                  ["Author", selected.author],
                  ["Created", selected.createdAt],
                  ["Status", selected.status],
                ].map(([label, value]) => (
                  <div key={label} className="flex items-center justify-between gap-3 px-3 py-2">
                    <span className="text-[10px] text-muted-foreground">{label}</span>
                    <span className="font-mono text-[10px]">{value}</span>
                  </div>
                ))}
              </div>
              <div>
                <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-subtle-foreground">
                  Changes
                </div>
                <ul className="space-y-1.5">
                  {selected.changes.map((change) => (
                    <li key={change} className="flex items-start gap-1.5 text-[11px] text-muted-foreground">
                      <Check className="mt-0.5 size-3 shrink-0 text-success" />
                      {change}
                    </li>
                  ))}
                </ul>
              </div>
              <div className="flex gap-2 border-t border-border pt-3">
                <Button
                  variant="secondary"
                  size="sm"
                  className="flex-1"
                  onClick={() => toast(`Restoring ${selected.label} (mock)`)}
                >
                  <RotateCcw className="size-3.5" /> Restore
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  className="flex-1"
                  onClick={() => toast.success(`${selected.label} promoted to production`)}
                >
                  <Rocket className="size-3.5" /> Deploy
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
            <CardContent className="p-4">
              <div className="flex items-center gap-2 text-xs font-medium">
                <GitBranch className="size-3.5 text-[#6d4aff]" /> Git-like, voice-native
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                Prompts, tools, workflow JSON, and voice settings are versioned together. In the
                backend milestone each snapshot maps to a Pipecat pipeline config hash.
              </p>
            </CardContent>
          </Card>
        </div>
      </div>
    </PageShell>
  );
}
