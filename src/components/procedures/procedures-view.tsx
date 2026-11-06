"use client";

import * as React from "react";
import {
  AlertTriangle,
  ArrowRight,
  ClipboardList,
  GitBranch,
  Loader2,
  Pencil,
  Plus,
  Trash2,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import type { Procedure } from "@/lib/types";
import {
  createProcedure,
  deleteProcedure,
  listProcedures,
  updateProcedure,
} from "@/lib/oneone-api";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

interface ProcedureForm {
  name: string;
  description: string;
  trigger: string;
  steps: string;
  enabled: boolean;
}

const emptyForm: ProcedureForm = {
  name: "",
  description: "",
  trigger: "",
  steps: "",
  enabled: true,
};

function formFromProcedure(procedure: Procedure): ProcedureForm {
  return {
    name: procedure.name,
    description: procedure.description,
    trigger: procedure.trigger,
    steps: procedure.steps.join("\n"),
    enabled: procedure.enabled,
  };
}

function stepsFromText(value: string): string[] {
  return value
    .split("\n")
    .map((step) => step.trim())
    .filter(Boolean);
}

export function ProceduresView({ agentId }: { agentId?: string }) {
  const [procedures, setProcedures] = React.useState<Procedure[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<Procedure | null>(null);
  const [form, setForm] = React.useState<ProcedureForm>(emptyForm);
  const [saving, setSaving] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      setProcedures(await listProcedures(agentId));
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load procedures.");
    } finally {
      setLoading(false);
    }
  }, [agentId]);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  function openCreate() {
    setEditing(null);
    setForm(emptyForm);
    setDialogOpen(true);
  }

  function openEdit(procedure: Procedure) {
    setEditing(procedure);
    setForm(formFromProcedure(procedure));
    setDialogOpen(true);
  }

  async function submit() {
    if (!agentId) {
      toast.error("Select an agent before creating a procedure.");
      return;
    }
    if (!form.name.trim()) {
      toast.error("Give the procedure a name.");
      return;
    }
    setSaving(true);
    try {
      const payload = {
        name: form.name.trim(),
        description: form.description.trim(),
        trigger: form.trigger.trim(),
        steps: stepsFromText(form.steps),
        enabled: form.enabled,
      };
      if (editing) {
        await updateProcedure(editing.id, payload);
        toast.success("Procedure updated");
      } else {
        await createProcedure({ agentId, ...payload });
        toast.success("Procedure created");
      }
      setDialogOpen(false);
      await refresh();
    } catch (cause) {
      toast.error("Could not save procedure", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function toggleEnabled(procedure: Procedure) {
    setBusyId(procedure.id);
    try {
      await updateProcedure(procedure.id, { enabled: !procedure.enabled });
      setProcedures((current) =>
        current.map((item) =>
          item.id === procedure.id ? { ...item, enabled: !item.enabled } : item
        )
      );
    } catch (cause) {
      toast.error("Could not update procedure", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function remove(procedure: Procedure) {
    setBusyId(procedure.id);
    try {
      await deleteProcedure(procedure.id);
      setProcedures((current) => current.filter((item) => item.id !== procedure.id));
      toast.success("Procedure deleted");
    } catch (cause) {
      toast.error("Could not delete procedure", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Procedures"
        description="Reusable playbooks that activate when a caller's intent matches a trigger."
        actions={
          <Button variant="primary" size="sm" onClick={openCreate} disabled={!agentId}>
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
          <Loader2 className="size-3.5 animate-spin" /> Loading procedures...
        </div>
      ) : procedures.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border-strong bg-surface-subtle/40 p-10 text-center">
          <ClipboardList className="mx-auto size-5 text-subtle-foreground" />
          <p className="mt-2 text-xs font-medium">No procedures yet</p>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {agentId
              ? "Describe a repeatable flow and the agent will follow it when the trigger matches."
              : "Open an agent to add procedures."}
          </p>
          {agentId ? (
            <Button variant="primary" size="sm" className="mt-3" onClick={openCreate}>
              <Plus className="size-3.5" /> New procedure
            </Button>
          ) : null}
        </div>
      ) : (
        <div className="grid gap-3 lg:grid-cols-2">
          {procedures.map((procedure, index) => (
            <Card
              key={procedure.id}
              className="group flex flex-col transition hover:border-border-strong"
            >
              <CardHeader className="pb-2">
                <div className="flex min-w-0 items-start gap-3">
                  <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-strong text-[11px] font-semibold text-muted-foreground">
                    {String(index + 1).padStart(2, "0")}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <CardTitle>{procedure.name}</CardTitle>
                      <Badge variant={procedure.enabled ? "success" : "neutral"} dot>
                        {procedure.enabled ? "Active" : "Paused"}
                      </Badge>
                    </div>
                    <CardDescription className="mt-1 leading-relaxed">
                      {procedure.description || "No description"}
                    </CardDescription>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Switch
                      checked={procedure.enabled}
                      disabled={busyId === procedure.id}
                      onCheckedChange={() => void toggleEnabled(procedure)}
                      aria-label={`Toggle ${procedure.name}`}
                    />
                    <button
                      type="button"
                      className="grid size-7 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong"
                      aria-label={`Edit ${procedure.name}`}
                      onClick={() => openEdit(procedure)}
                    >
                      <Pencil className="size-3.5" />
                    </button>
                    <button
                      type="button"
                      className="grid size-7 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong hover:text-danger"
                      aria-label={`Delete ${procedure.name}`}
                      disabled={busyId === procedure.id}
                      onClick={() => void remove(procedure)}
                    >
                      <Trash2 className="size-3.5" />
                    </button>
                  </div>
                </div>
              </CardHeader>
              <div className="px-5 pb-4">
                <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
                  <div className="flex items-center gap-1.5 text-[9px] uppercase tracking-wider text-subtle-foreground">
                    <Zap className="size-3" /> Trigger
                  </div>
                  <div className="mt-0.5 text-[11px] text-foreground">
                    {procedure.trigger || "No trigger configured"}
                  </div>
                </div>
              </div>
              <div className="mt-auto flex items-center justify-between border-t border-border px-5 py-2.5">
                <span className="flex items-center gap-1.5 text-[10px] text-muted-foreground">
                  <ClipboardList className="size-3" /> {procedure.steps.length} steps · updated{" "}
                  {new Date(procedure.updatedAt).toLocaleDateString("en-US", {
                    month: "short",
                    day: "numeric",
                  })}
                </span>
                <Button variant="ghost" size="xs" onClick={() => openEdit(procedure)}>
                  Edit
                </Button>
              </div>
            </Card>
          ))}
          {agentId ? (
            <button
              type="button"
              onClick={openCreate}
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
          ) : null}
        </div>
      )}

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editing ? "Edit procedure" : "New procedure"}</DialogTitle>
            <DialogDescription>
              Procedures run when the caller's intent matches the trigger.
            </DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-3">
            <Field label="Name">
              <Input
                value={form.name}
                onChange={(event) => setForm((current) => ({ ...current, name: event.target.value }))}
                placeholder="Reschedule a booking"
              />
            </Field>
            <Field label="Description">
              <Input
                value={form.description}
                onChange={(event) =>
                  setForm((current) => ({ ...current, description: event.target.value }))
                }
                placeholder="What this procedure accomplishes"
              />
            </Field>
            <Field label="Trigger" description="Intent or phrase that activates the procedure.">
              <Input
                value={form.trigger}
                onChange={(event) =>
                  setForm((current) => ({ ...current, trigger: event.target.value }))
                }
                placeholder="caller wants to change an existing reservation"
              />
            </Field>
            <Field label="Steps" description="One step per line.">
              <Textarea
                value={form.steps}
                onChange={(event) =>
                  setForm((current) => ({ ...current, steps: event.target.value }))
                }
                placeholder={"Confirm the booking reference\nLook up the reservation\nOffer available alternatives"}
              />
            </Field>
            <label className="flex items-center justify-between rounded-lg border border-border px-3 py-2">
              <span className="text-xs font-medium">Enabled</span>
              <Switch
                checked={form.enabled}
                onCheckedChange={(value) =>
                  setForm((current) => ({ ...current, enabled: value }))
                }
              />
            </label>
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setDialogOpen(false)}>
              Cancel
            </Button>
            <Button variant="primary" size="sm" onClick={() => void submit()} disabled={saving}>
              {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {editing ? "Save changes" : "Create procedure"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
