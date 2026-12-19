"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Check, ChevronDown, Plus, Sparkles } from "lucide-react";
import { toast } from "sonner";
import type { AuthSession } from "@/lib/auth-types";
import { planLabel, workspaceInitial } from "@/lib/auth-types";
import { createWorkspace, switchWorkspace } from "@/lib/oneone-auth";
import { cn } from "@/lib/utils";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export function WorkspaceSwitcher({
  session,
  onNavigate,
  compact = false,
}: {
  session: AuthSession;
  onNavigate?: () => void;
  compact?: boolean;
}) {
  const router = useRouter();
  const [busy, setBusy] = React.useState<string | null>(null);
  const [createOpen, setCreateOpen] = React.useState(false);
  const current = session.workspace;

  async function handleSwitch(workspaceId: string) {
    if (workspaceId === current.id || busy) return;
    setBusy(workspaceId);
    try {
      await switchWorkspace(workspaceId);
      toast.success("Workspace switched");
      onNavigate?.();
      router.push("/");
      router.refresh();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not switch workspace");
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            className={cn(
              "flex w-full items-center gap-2.5 rounded-lg border border-border bg-surface px-2 text-left shadow-[0_1px_1px_rgba(20,20,19,0.02)] transition hover:border-border-strong",
              compact ? "py-1.5" : "py-2"
            )}
          >
            <span className="grid size-7 shrink-0 place-items-center rounded-md bg-[#dcf2e4] text-[10px] font-semibold text-[#17643a]">
              {workspaceInitial(current.name)}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[11px] font-medium">{current.name}</span>
              <span className="block truncate text-[10px] text-muted-foreground">
                {planLabel(current.plan)}
              </span>
            </span>
            <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-[240px]">
          <DropdownMenuLabel>Workspaces</DropdownMenuLabel>
          {session.workspaces.map((workspace) => (
            <DropdownMenuItem
              key={workspace.id}
              className="gap-2"
              disabled={busy !== null}
              onSelect={() => {
                void handleSwitch(workspace.id);
              }}
            >
              <span className="grid size-5 place-items-center rounded bg-surface-strong text-[9px] font-semibold text-muted-foreground">
                {workspaceInitial(workspace.name)}
              </span>
              <span className="min-w-0 flex-1 truncate">{workspace.name}</span>
              {workspace.id === current.id ? (
                <Check className="size-3.5 text-success" />
              ) : null}
            </DropdownMenuItem>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => setCreateOpen(true)}>
            <Plus className="size-3.5" /> Create workspace
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <Link href="/settings" onClick={onNavigate}>
              <Sparkles className="size-3.5" /> Workspace settings
            </Link>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      <CreateWorkspaceDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreated={async (workspaceId) => {
          setCreateOpen(false);
          await handleSwitch(workspaceId);
        }}
      />
    </>
  );
}

function CreateWorkspaceDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (workspaceId: string) => Promise<void>;
}) {
  const [name, setName] = React.useState("");
  const nameId = React.useId();
  const [busy, setBusy] = React.useState(false);

  async function handleCreate() {
    if (!name.trim() || busy) return;
    setBusy(true);
    try {
      const workspace = await createWorkspace(name.trim());
      setName("");
      toast.success("Workspace created", {
        description: `${workspace.name} is ready.`,
      });
      await onCreated(workspace.id);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not create workspace");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create workspace</DialogTitle>
          <DialogDescription>
            Workspaces keep agents, conversations, and credentials isolated from each other.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Workspace name" htmlFor={nameId}>
            <Input
              id={nameId}
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Acme Support"
              autoFocus
            />
          </Field>
          <p className="rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] leading-relaxed text-muted-foreground">
            You will be the owner. You can invite teammates and issue API keys from workspace
            settings.
          </p>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!name.trim() || busy}
            onClick={() => void handleCreate()}
          >
            {busy ? "Creating..." : "Create workspace"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
