"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { Loader2, Plus, Sparkles } from "lucide-react";
import { toast } from "sonner";
import type { Voice } from "@/lib/types";
import { Button } from "@/components/ui/button";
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
import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { createAgent, listVoices } from "@/lib/oneone-api";

function CreateAgentDialog({
  open,
  onOpenChange,
  initialTemplate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initialTemplate: string;
}) {
  const [name, setName] = React.useState("");
  const nameId = React.useId();
  const [description, setDescription] = React.useState("");
  const [template, setTemplate] = React.useState(initialTemplate);
  const [voice, setVoice] = React.useState("");
  const [voices, setVoices] = React.useState<Voice[]>([]);
  const [voicesError, setVoicesError] = React.useState<string | null>(null);
  const [creating, setCreating] = React.useState(false);
  const router = useRouter();

  React.useEffect(() => {
    if (open) setTemplate(initialTemplate);
  }, [open, initialTemplate]);

  React.useEffect(() => {
    if (!open || voices.length > 0) return;
    let cancelled = false;
    void listVoices()
      .then((items) => {
        if (cancelled) return;
        setVoices(items);
        setVoicesError(null);
      })
      .catch((cause) => {
        if (cancelled) return;
        setVoicesError(
          cause instanceof Error ? cause.message : "Could not load the voice catalog."
        );
      });
    return () => {
      cancelled = true;
    };
  }, [open, voices.length]);

  async function create() {
    if (!name.trim() || creating) return;
    setCreating(true);
    try {
      const agent = await createAgent({
        name: name.trim(),
        description: description.trim(),
        voiceId: voice,
        template,
      });
      onOpenChange(false);
      setName("");
      setDescription("");
      toast.success("Agent created", {
        description: `${agent.name} is ready to configure.`,
      });
      router.push(`/agents/${agent.id}/agent`);
    } catch (error) {
      toast.error("Could not create the agent", {
        description: error instanceof Error ? error.message : "Check the API connection.",
      });
    } finally {
      setCreating(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create a new agent</DialogTitle>
          <DialogDescription>
            Start from a template or a blank canvas. You can tune prompts, voice, and tools
            after creating it.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          <Field label="Agent name" htmlFor={nameId}>
            <Input
              id={nameId}
              autoFocus
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="e.g. Hotel Reservation Agent"
            />
          </Field>
          <Field label="Description" hint="Optional">
            <Textarea
              className="min-h-16"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="What should this agent take care of?"
            />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Template">
              <Select value={template} onValueChange={setTemplate}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="blank">Blank agent</SelectItem>
                  <SelectItem value="support">Customer support</SelectItem>
                  <SelectItem value="booking">Bookings & reservations</SelectItem>
                  <SelectItem value="sales">Lead qualification</SelectItem>
                  <SelectItem value="reminders">Appointment reminders</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label="Voice" hint="Optional">
              <Select value={voice || "connection-default"}
                onValueChange={(value) => setVoice(value === "connection-default" ? "" : value)}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="connection-default">Use connection’s TTS model</SelectItem>
                  {voices.map((item) => (
                    <SelectItem key={item.id} value={item.id}>
                      {item.name} · {item.provider}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </div>
          {voicesError ? (
            <p className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[10px] text-danger">
              {voicesError}
            </p>
          ) : null}
          <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
            <Sparkles className="mt-0.5 size-3.5 shrink-0 text-[#8b5cf6]" />
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              Tip: describe the outcome, guardrails, and tools you need after the agent is
              created.
            </p>
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => void create()}
            disabled={!name.trim() || creating}
          >
            {creating ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Create agent
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function CreateAgentButton({
  variant = "default",
  className,
  initialTemplate = "blank",
}: {
  variant?: "default" | "icon" | "menu-item";
  className?: string;
  initialTemplate?: string;
}) {
  const [open, setOpen] = React.useState(false);

  const dialog = (
    <CreateAgentDialog open={open} onOpenChange={setOpen} initialTemplate={initialTemplate} />
  );

  if (variant === "menu-item") {
    return (
      <>
        <DropdownMenuItem
          onSelect={(event) => {
            event.preventDefault();
            setOpen(true);
          }}
        >
          <Plus className="size-3.5" /> New agent
        </DropdownMenuItem>
        {dialog}
      </>
    );
  }

  if (variant === "icon") {
    return (
      <>
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="Create agent"
          className={cn(
            "grid place-items-center rounded-md transition-colors",
            className
          )}
        >
          <Plus className="size-3.5" />
        </button>
        {dialog}
      </>
    );
  }

  return (
    <>
      <Button variant="primary" size="sm" onClick={() => setOpen(true)}>
        <Plus className="size-3.5" /> New agent
      </Button>
      {dialog}
    </>
  );
}

export function CreateAgentTemplateButton({
  template,
  name,
  description,
  icon,
  tone,
}: {
  template: string;
  name: string;
  description: string;
  icon: React.ReactNode;
  tone: string;
}) {
  const [open, setOpen] = React.useState(false);

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="group flex items-start gap-3 rounded-xl border border-border bg-surface p-4 text-left transition hover:border-border-strong hover:shadow-[0_8px_24px_-18px_rgba(20,20,19,0.3)]"
      >
        <span className={`grid size-9 shrink-0 place-items-center rounded-lg text-base ${tone}`}>
          {icon}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold">{name}</span>
            <Plus className="size-3.5 text-subtle-foreground transition group-hover:text-foreground" />
          </span>
          <span className="mt-1 block text-[11px] leading-relaxed text-muted-foreground">
            {description}
          </span>
        </span>
      </button>
      <CreateAgentDialog open={open} onOpenChange={setOpen} initialTemplate={template} />
    </>
  );
}
