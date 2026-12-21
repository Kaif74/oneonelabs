"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ChevronDown,
  Clipboard,
  Copy,
  Download,
  MoreHorizontal,
  PhoneCall,
  Settings,
  Menu,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent } from "@/lib/types";
import type { AuthSession } from "@/lib/auth-types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AgentAvatar } from "@/components/common/agent-avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { AgentSidebarContent } from "./sidebars";
import { UserMenu } from "./user-menu";
import { useAgentPreview } from "@/components/agents/agent-preview";
import { publishAgentRelease, useAgentPublishing } from "@/lib/agent-publication";
import { duplicateAgent, updateAgent } from "@/lib/oneone-api";

export function AgentTopbar({ agent, session }: { agent: Agent; session: AuthSession }) {
  const router = useRouter();
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const mobileNavigationTrigger = React.useRef<HTMLButtonElement>(null);
  const agentHeading = React.useRef<HTMLHeadingElement>(null);
  const [busy, setBusy] = React.useState(false);
  const publishing = useAgentPublishing(agent.id);
  const controlsBusy = busy || publishing;
  const { openPreview } = useAgentPreview();

  function restoreMobileNavigationFocus(event: Event) {
    event.preventDefault();
    if (document.activeElement?.closest('[role="dialog"], [role="alertdialog"]')) return;
    const trigger = mobileNavigationTrigger.current;
    if (trigger?.isConnected) {
      trigger.focus({ preventScroll: true });
      if (document.activeElement === trigger) return;
    }
    agentHeading.current?.focus({ preventScroll: true });
  }

  function copyId() {
    void navigator.clipboard
      .writeText(agent.id)
      .then(() => toast.success("Agent ID copied", { description: agent.id }))
      .catch(() => toast.error("Could not copy the agent ID"));
  }

  function exportConfig() {
    const payload = {
      id: agent.id,
      name: agent.name,
      description: agent.description,
      status: agent.status,
      voice_id: agent.voiceId,
      voice_name: agent.voiceName,
      llm_provider: agent.llmProvider,
      llm_model: agent.llmModel,
      language: agent.language,
      temperature: agent.temperature,
      tags: agent.tags,
      first_message: agent.firstMessage,
      system_prompt: agent.systemPrompt,
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" })
    );
    const link = document.createElement("a");
    link.href = url;
    link.download = `${agent.id}.json`;
    link.click();
    URL.revokeObjectURL(url);
    toast.success("Agent configuration exported");
  }

  async function duplicate() {
    setBusy(true);
    try {
      const copy = await duplicateAgent(agent.id);
      toast.success(`${copy.name} created`);
      router.push(`/agents/${copy.id}`);
      router.refresh();
    } catch (cause) {
      toast.error("Could not duplicate the agent", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  async function publish() {
    if (controlsBusy) return;
    const pending = publishAgentRelease(agent.id);
    if (!pending) return;
    try {
      await pending;
      toast.success("Release published", {
        description: agent.status === "paused"
          ? "The agent is still paused. Resume it separately to accept new calls."
          : "Active sessions retain their configuration.",
      });
      router.refresh();
    } catch (cause) {
      toast.error("Could not publish the agent", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    }
  }

  async function setStatus(status: Agent["status"], label: string) {
    setBusy(true);
    try {
      await updateAgent(agent.id, { status });
      toast.success(label);
      router.refresh();
    } catch (cause) {
      toast.error("Could not update the agent status", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-4 border-b border-border bg-background/90 px-4 backdrop-blur-md lg:px-5">
      <div className="flex min-w-0 items-center gap-2.5">
        <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
          <SheetTrigger asChild>
            <button
              type="button"
              ref={mobileNavigationTrigger}
              className="grid size-8 place-items-center rounded-md text-muted-foreground hover:bg-surface-strong lg:hidden"
              aria-label="Open agent navigation"
            >
              <Menu className="size-4" />
            </button>
          </SheetTrigger>
          <SheetContent
            side="left"
            className="max-w-[280px] p-0"
            hideClose
            onCloseAutoFocus={restoreMobileNavigationFocus}
          >
            <SheetTitle className="sr-only">Agent navigation</SheetTitle>
            <AgentSidebarContent
              agentId={agent.id}
              onNavigate={() => setMobileOpen(false)}
              session={session}
              agent={agent}
            />
          </SheetContent>
        </Sheet>
        <AgentAvatar
          initials={agent.initials}
          color={agent.color}
          size="sm"
          status={agent.status}
          className="hidden sm:inline-grid"
        />
        <h2 ref={agentHeading} tabIndex={-1} className="truncate text-[13px] font-medium">
          {agent.name}
        </h2>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="grid size-6 place-items-center rounded text-muted-foreground transition hover:bg-surface-strong hover:text-foreground"
              aria-label="Agent actions"
            >
              <MoreHorizontal className="size-4" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-56">
            <DropdownMenuLabel>Agent</DropdownMenuLabel>
            <DropdownMenuItem onSelect={copyId}>
              <Copy className="size-3.5" /> Copy agent ID
            </DropdownMenuItem>
            <DropdownMenuItem disabled={controlsBusy} onSelect={() => void duplicate()}>
              <Clipboard className="size-3.5" /> Duplicate agent
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={exportConfig}>
              <Download className="size-3.5" /> Export config
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild>
              <Link href={`/agents/${agent.id}/settings`}>
                <Settings className="size-3.5" /> Agent settings
              </Link>
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <Badge
          variant={agent.status === "active" ? "success" : agent.status === "draft" ? "neutral" : "warning"}
          dot
          className="hidden md:inline-flex"
        >
          {agent.status === "active" ? "Active status" : agent.status === "draft" ? "Draft status" : "Paused"}
        </Badge>
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        <Button variant="secondary" size="sm" aria-label="Open agent preview" onClick={openPreview}>
          <PhoneCall className="size-3.5" />
          <span className="hidden sm:inline">Preview</span>
        </Button>
        <div className="flex">
          <Button
            variant="primary"
            size="sm"
            className="rounded-r-none pr-2.5"
            disabled={controlsBusy}
            onClick={() => void publish()}
          >
            Publish
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className="grid h-8 w-6 place-items-center rounded-r-lg border-l border-white/20 bg-foreground text-white transition hover:bg-[#2b2b29]"
                aria-label="Publish options"
              >
                <ChevronDown className="size-3.5" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              <DropdownMenuLabel>Publish</DropdownMenuLabel>
              <DropdownMenuItem
                disabled={controlsBusy}
                onSelect={() => void publish()}
              >
                Publish current draft
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={controlsBusy || agent.status !== "active"}
                onSelect={() => void setStatus("draft", "Status set to draft. Published release unchanged.")}
              >
                Set status to draft
              </DropdownMenuItem>
              {agent.status === "paused" ? (
                <DropdownMenuItem
                  disabled={controlsBusy}
                  onSelect={() => void setStatus("active", "Agent resumed")}
                >
                  Resume agent
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem
                  disabled={controlsBusy}
                  onSelect={() => void setStatus("paused", "Agent paused")}
                >
                  Pause agent
                </DropdownMenuItem>
              )}
              <DropdownMenuSeparator />
              <DropdownMenuItem asChild>
                <Link href={`/agents/${agent.id}/versions`}>View version history</Link>
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={copyId}>
                <Copy className="size-3.5" /> Copy agent ID
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
        <UserMenu session={session} />
      </div>
    </header>
  );
}
