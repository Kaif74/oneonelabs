"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { Plus, Sparkles } from "lucide-react";
import { toast } from "sonner";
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
import { voices } from "@/lib/mock-data";
import { createAgent } from "@/lib/oneone-client";

export function CreateAgentButton({
  variant = "default",
  className,
}: {
  variant?: "default" | "icon" | "menu-item";
  className?: string;
}) {
  const [open, setOpen] = React.useState(false);
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [template, setTemplate] = React.useState("blank");
  const [voice, setVoice] = React.useState("aria");
  const [creating, setCreating] = React.useState(false);
  const router = useRouter();

  async function create() {
    if (!name.trim() || creating) return;
    setCreating(true);
    try {
      const agent = await createAgent({
        name: name.trim(),
        description: description.trim(),
        voiceId: voice,
        voiceName: voices.find((item) => item.id === voice)?.name ?? "Aria",
        template,
      });
      setOpen(false);
      setName("");
      setDescription("");
      toast.success("Agent created", {
        description: `${agent.name} is ready to configure.`,
      });
      router.push(`/agents/${agent.id}/agent`);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not create the agent.");
    } finally {
      setCreating(false);
    }
  }

  const dialog = (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create a new agent</DialogTitle>
          <DialogDescription>
            Start from a template or a blank canvas. You can tune prompts, voice, and tools
            after creating it.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          <Field label="Agent name">
            <Input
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
            <Field label="Voice">
              <Select value={voice} onValueChange={setVoice}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {voices.slice(0, 5).map((item) => (
                    <SelectItem key={item.id} value={item.id}>
                      {item.name} · {item.provider}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </div>
          <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
            <Sparkles className="mt-0.5 size-3.5 shrink-0 text-[#8b5cf6]" />
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              Tip: describe the outcome, guardrails, and tools you need. Architect can draft
              the full configuration for you.
            </p>
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={create}
            disabled={!name.trim() || creating}
          >
            {creating ? "Creating..." : "Create agent"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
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
