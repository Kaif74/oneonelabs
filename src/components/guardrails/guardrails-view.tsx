"use client";

import * as React from "react";
import {
  AlertTriangle,
  Ban,
  Check,
  EyeOff,
  Loader2,
  Pencil,
  Plus,
  Save,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { toast } from "sonner";
import type { Guardrail, GuardrailAction, GuardrailKind } from "@/lib/types";
import {
  createGuardrail,
  deleteGuardrail,
  listGuardrails,
  updateGuardrail,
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
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

const kinds: { value: GuardrailKind; label: string; description: string }[] = [
  {
    value: "blocklist",
    label: "Blocklist",
    description: "Block exact phrases or keywords listed in the config.",
  },
  {
    value: "topic",
    label: "Topic filter",
    description: "Detect and block configured conversation topics.",
  },
  {
    value: "pii",
    label: "PII redaction",
    description: "Mask emails, phone numbers, cards, and government IDs.",
  },
  {
    value: "length",
    label: "Length limit",
    description: "Cap reply length using a max_characters value.",
  },
  {
    value: "custom",
    label: "Custom rule",
    description: "Free-form rule evaluated by the runtime.",
  },
];

const actions: { value: GuardrailAction; label: string }[] = [
  { value: "block", label: "Block the turn" },
  { value: "warn", label: "Warn and continue" },
  { value: "redact", label: "Redact the match" },
];

interface GuardrailForm {
  name: string;
  kind: GuardrailKind;
  action: GuardrailAction;
  config: string;
  enabled: boolean;
}

const emptyForm: GuardrailForm = {
  name: "",
  kind: "blocklist",
  action: "block",
  config: "{}",
  enabled: true,
};

function formFromGuardrail(guardrail: Guardrail): GuardrailForm {
  return {
    name: guardrail.name,
    kind: guardrail.kind,
    action: guardrail.action,
    config: JSON.stringify(guardrail.config ?? {}, null, 2),
    enabled: guardrail.enabled,
  };
}

function kindLabel(kind: GuardrailKind): string {
  return kinds.find((item) => item.value === kind)?.label ?? kind;
}

export function GuardrailsView({ agentId }: { agentId?: string }) {
  const [guardrails, setGuardrails] = React.useState<Guardrail[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [editing, setEditing] = React.useState<Guardrail | null>(null);
  const [form, setForm] = React.useState<GuardrailForm>(emptyForm);
  const [saving, setSaving] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  const refresh = React.useCallback(async () => {
    setLoading(true);
    try {
      setGuardrails(await listGuardrails(agentId));
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load guardrails.");
    } finally {
      setLoading(false);
    }
  }, [agentId]);

  React.useEffect(() => {
    void refresh();
  }, [refresh]);

  const enabledCount = guardrails.filter((item) => item.enabled).length;
  const blockingCount = guardrails.filter(
    (item) => item.enabled && item.action === "block"
  ).length;

  function openCreate() {
    setEditing(null);
    setForm(emptyForm);
    setDialogOpen(true);
  }

  function openEdit(guardrail: Guardrail) {
    setEditing(guardrail);
    setForm(formFromGuardrail(guardrail));
    setDialogOpen(true);
  }

  async function submit() {
    if (!agentId) {
      toast.error("Open an agent to configure guardrails.");
      return;
    }
    if (!form.name.trim()) {
      toast.error("Give the guardrail a name.");
      return;
    }
    let config: Record<string, unknown>;
    try {
      const parsed = JSON.parse(form.config || "{}") as unknown;
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Config must be a JSON object.");
      }
      config = parsed as Record<string, unknown>;
    } catch (cause) {
      toast.error("Config must be a valid JSON object", {
        description: cause instanceof Error ? cause.message : undefined,
      });
      return;
    }

    setSaving(true);
    try {
      if (editing) {
        await updateGuardrail(editing.id, {
          name: form.name.trim(),
          kind: form.kind,
          action: form.action,
          config,
          enabled: form.enabled,
        });
        toast.success("Guardrail updated");
      } else {
        await createGuardrail({
          agentId,
          name: form.name.trim(),
          kind: form.kind,
          action: form.action,
          config,
          enabled: form.enabled,
        });
        toast.success("Guardrail created");
      }
      setDialogOpen(false);
      await refresh();
    } catch (cause) {
      toast.error("Could not save the guardrail", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function toggle(guardrail: Guardrail) {
    setBusyId(guardrail.id);
    try {
      const updated = await updateGuardrail(guardrail.id, {
        enabled: !guardrail.enabled,
      });
      setGuardrails((current) =>
        current.map((item) => (item.id === guardrail.id ? updated : item))
      );
    } catch (cause) {
      toast.error("Could not update the guardrail", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function remove(guardrail: Guardrail) {
    if (!window.confirm(`Delete “${guardrail.name}”? This cannot be undone.`)) return;
    setBusyId(guardrail.id);
    try {
      await deleteGuardrail(guardrail.id);
      setGuardrails((current) => current.filter((item) => item.id !== guardrail.id));
      toast.success("Guardrail deleted");
    } catch (cause) {
      toast.error("Could not delete the guardrail", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Guardrails"
        description="Rules the runtime checks on every turn before a reply is spoken."
        actions={
          <Button variant="primary" size="sm" onClick={openCreate} disabled={!agentId}>
            <Plus className="size-3.5" /> New guardrail
          </Button>
        }
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-3">
        {[
          { label: "Rules", value: guardrails.length, detail: "configured on this agent" },
          { label: "Enabled", value: enabledCount, detail: "checked at runtime" },
          { label: "Blocking", value: blockingCount, detail: "stop the turn" },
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

      {loading ? (
        <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" /> Loading guardrails...
        </div>
      ) : guardrails.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border-strong bg-surface-subtle/40 p-10 text-center">
          <ShieldCheck className="mx-auto size-5 text-subtle-foreground" />
          <p className="mt-2 text-xs font-medium">No guardrails yet</p>
          <p className="mt-1 text-[11px] text-muted-foreground">
            {agentId
              ? "Add a rule to block unsafe topics, redact PII, or cap reply length."
              : "Open an agent to add guardrails."}
          </p>
          {agentId ? (
            <Button variant="primary" size="sm" className="mt-3" onClick={openCreate}>
              <Plus className="size-3.5" /> New guardrail
            </Button>
          ) : null}
        </div>
      ) : (
        <div className="space-y-2.5">
          {guardrails.map((guardrail) => (
            <Card key={guardrail.id} className="p-4">
              <div className="flex items-start gap-3">
                <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg bg-surface-strong text-muted-foreground">
                  {guardrail.kind === "pii" ? (
                    <EyeOff className="size-4" />
                  ) : guardrail.action === "block" ? (
                    <Ban className="size-4" />
                  ) : (
                    <ShieldCheck className="size-4" />
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-xs font-semibold">{guardrail.name}</h3>
                    <Badge variant="outline">{kindLabel(guardrail.kind)}</Badge>
                    <Badge
                      variant={
                        guardrail.action === "block"
                          ? "danger"
                          : guardrail.action === "warn"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {guardrail.action}
                    </Badge>
                    <Badge variant={guardrail.enabled ? "success" : "neutral"} dot>
                      {guardrail.enabled ? "Active" : "Paused"}
                    </Badge>
                  </div>
                  <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                    {kinds.find((item) => item.value === guardrail.kind)?.description}
                  </p>
                  <pre className="mt-2 max-h-24 overflow-auto rounded-lg border border-border bg-surface-subtle p-2 text-[10px] leading-relaxed text-muted-foreground">
                    {JSON.stringify(guardrail.config ?? {}, null, 2)}
                  </pre>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Switch
                    checked={guardrail.enabled}
                    disabled={busyId === guardrail.id}
                    onCheckedChange={() => void toggle(guardrail)}
                    aria-label={`Toggle ${guardrail.name}`}
                  />
                  <button
                    type="button"
                    className="grid size-7 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong"
                    aria-label={`Edit ${guardrail.name}`}
                    onClick={() => openEdit(guardrail)}
                  >
                    <Pencil className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    className="grid size-7 place-items-center rounded-md text-muted-foreground transition hover:bg-surface-strong hover:text-danger"
                    aria-label={`Delete ${guardrail.name}`}
                    disabled={busyId === guardrail.id}
                    onClick={() => void remove(guardrail)}
                  >
                    <Trash2 className="size-3.5" />
                  </button>
                </div>
              </div>
            </Card>
          ))}
        </div>
      )}

      <Card className="mt-6 bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
        <CardContent className="p-4">
          <div className="flex items-center gap-2 text-xs font-medium">
            <ShieldCheck className="size-3.5 text-[#6d4aff]" /> How guardrails run
          </div>
          <p className="mt-1.5 max-w-3xl text-[11px] leading-relaxed text-muted-foreground">
            The runtime evaluates enabled guardrails against the caller message and the model
            output. A blocking rule stops the turn before speech; redaction rules mask the match
            in place. Changes take effect on the next turn without redeploying the agent.
          </p>
        </CardContent>
      </Card>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{editing ? "Edit guardrail" : "New guardrail"}</DialogTitle>
            <DialogDescription>
              Rules are stored per agent and evaluated on every conversation turn.
            </DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-3">
            <Field label="Name">
              <Input
                value={form.name}
                onChange={(event) =>
                  setForm((current) => ({ ...current, name: event.target.value }))
                }
                placeholder="Block competitor mentions"
              />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Rule type">
                <Select
                  value={form.kind}
                  onValueChange={(value) =>
                    setForm((current) => ({ ...current, kind: value as GuardrailKind }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {kinds.map((kind) => (
                      <SelectItem key={kind.value} value={kind.value}>
                        {kind.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Action">
                <Select
                  value={form.action}
                  onValueChange={(value) =>
                    setForm((current) => ({ ...current, action: value as GuardrailAction }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {actions.map((action) => (
                      <SelectItem key={action.value} value={action.value}>
                        {action.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            </div>
            <Field
              label="Config"
              description='JSON object, e.g. {"phrases": ["refund guarantee"]} or {"max_characters": 400}.'
            >
              <Textarea
                value={form.config}
                onChange={(event) =>
                  setForm((current) => ({ ...current, config: event.target.value }))
                }
                className="min-h-32 font-mono text-[11px]"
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
            <Button
              variant="primary"
              size="sm"
              onClick={() => void submit()}
              disabled={saving}
            >
              {saving ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
              {editing ? "Save changes" : "Create guardrail"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
