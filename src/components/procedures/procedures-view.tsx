"use client";

import * as React from "react";
import {
  ArrowRight,
  ClipboardList,
  GitBranch,
  MoreHorizontal,
  Plus,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { procedures } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

export function ProceduresView({ agentId }: { agentId?: string }) {
  return (
    <PageShell>
      <PageHeader
        title="Procedures"
        description="Reusable playbooks that activate when a caller's intent matches a trigger."
        actions={
          <Button
            variant="primary"
            size="sm"
            onClick={() => toast("Procedure editor lands in the next milestone")}
          >
            <Plus className="size-3.5" /> New procedure
          </Button>
        }
      />

      <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-[linear-gradient(110deg,#fcfbf7,#f7f4ff)] px-4 py-3">
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <GitBranch className="size-3.5 text-[#6d4aff]" />
          Procedures keep complex flows deterministic without hard-coding every turn.
        </div>
        <Button variant="secondary" size="sm" asChild>
          <a href={agentId ? `/agents/${agentId}/workflow` : "/agents"}>
            Open workflow <ArrowRight className="size-3.5" />
          </a>
        </Button>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        {procedures.map((procedure, index) => (
          <Card key={procedure.id} className="group flex flex-col transition hover:border-border-strong">
            <CardHeader className="pb-2">
              <div className="flex min-w-0 items-start gap-3">
                <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-strong text-[11px] font-semibold text-muted-foreground">
                  {String(index + 1).padStart(2, "0")}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <CardTitle>{procedure.name}</CardTitle>
                    <Badge variant={procedure.status === "active" ? "success" : "neutral"} dot>
                      {procedure.status === "active" ? "Active" : "Draft"}
                    </Badge>
                  </div>
                  <CardDescription className="mt-1 leading-relaxed">
                    {procedure.description}
                  </CardDescription>
                </div>
                <button
                  type="button"
                  className="grid size-7 shrink-0 place-items-center rounded-md text-muted-foreground opacity-0 transition hover:bg-surface-strong group-hover:opacity-100"
                  aria-label="Procedure actions"
                >
                  <MoreHorizontal className="size-4" />
                </button>
              </div>
            </CardHeader>
            <div className="px-5 pb-4">
              <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
                <div className="flex items-center gap-1.5 text-[9px] uppercase tracking-wider text-subtle-foreground">
                  <Zap className="size-3" /> Trigger
                </div>
                <div className="mt-0.5 text-[11px] text-foreground">{procedure.trigger}</div>
              </div>
            </div>
            <div className="mt-auto flex items-center justify-between border-t border-border px-5 py-2.5">
              <span className="flex items-center gap-1.5 text-[10px] text-muted-foreground">
                <ClipboardList className="size-3" /> {procedure.steps} steps · updated{" "}
                {procedure.updatedAt}
              </span>
              <Button variant="ghost" size="xs">
                Edit
              </Button>
            </div>
          </Card>
        ))}
        <button
          type="button"
          onClick={() => toast("Procedure editor lands in the next milestone")}
          className={cn(
            "flex min-h-[190px] flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border-strong",
            "bg-surface-subtle/40 p-4 text-muted-foreground transition hover:border-[#c4c3bd] hover:bg-surface-subtle hover:text-foreground"
          )}
        >
          <span className="grid size-8 place-items-center rounded-full border border-border bg-surface">
            <Plus className="size-4" />
          </span>
          <span className="text-xs font-medium">New procedure</span>
          <span className="text-[10px] text-subtle-foreground">
            Describe a repeatable flow
          </span>
        </button>
      </div>
    </PageShell>
  );
}
