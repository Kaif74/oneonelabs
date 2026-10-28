"use client";

import * as React from "react";
import Link from "next/link";
import {
  Archive,
  ChevronDown,
  Clipboard,
  Compass,
  Copy,
  Download,
  MoreHorizontal,
  PhoneCall,
  Plus,
  Star,
  Menu,
  Variable,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent } from "@/lib/types";
import type { AuthSession } from "@/lib/auth-types";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { AgentAvatar } from "@/components/common/agent-avatar";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { AgentSidebarContent } from "./sidebars";
import { UserMenu } from "./user-menu";
import { useAgentPreview } from "@/components/agents/agent-preview";

export function AgentTopbar({ agent, session }: { agent: Agent; session: AuthSession }) {
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const [varsOpen, setVarsOpen] = React.useState(false);
  const [starred, setStarred] = React.useState(agent.id === "hotel-reservation-agent");
  const [variables, setVariables] = React.useState([
    { key: "current_date", value: "2026-10-27", system: true },
    { key: "guest_name", value: "Sarah", system: false },
  ]);
  const { openPreview } = useAgentPreview();

  function copyId() {
    if (typeof navigator !== "undefined" && navigator.clipboard) {
      navigator.clipboard.writeText(agent.id);
    }
    toast.success("Agent ID copied", { description: agent.id });
  }

  return (
    <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-4 border-b border-border bg-background/90 px-4 backdrop-blur-md lg:px-5">
      <div className="flex min-w-0 items-center gap-2.5">
        <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            className="grid size-8 place-items-center rounded-md text-muted-foreground hover:bg-surface-strong lg:hidden"
            aria-label="Open agent navigation"
          >
            <Menu className="size-4" />
          </button>
          <SheetContent side="left" className="max-w-[280px] p-0" hideClose>
            <SheetTitle className="sr-only">Agent navigation</SheetTitle>
            <AgentSidebarContent
              agentId={agent.id}
              onNavigate={() => setMobileOpen(false)}
              session={session}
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
        <span className="truncate text-[13px] font-medium">{agent.name}</span>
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
            <DropdownMenuItem
              onSelect={() => toast.success("Agent duplicated in mock mode")}
            >
              <Clipboard className="size-3.5" /> Duplicate agent
            </DropdownMenuItem>
            <DropdownMenuItem
              onSelect={() => toast.success("Configuration export queued")}
            >
              <Download className="size-3.5" /> Export config
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              destructive
              onSelect={() => toast("Archive is disabled in the prototype")}
            >
              <Archive className="size-3.5" /> Archive agent
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <button
          type="button"
          onClick={() => setStarred((value) => !value)}
          className="hidden size-6 place-items-center rounded text-muted-foreground transition hover:bg-surface-strong hover:text-foreground sm:grid"
          aria-label={starred ? "Remove from favorites" : "Add to favorites"}
        >
          <Star className={starred ? "size-3.5 fill-foreground text-foreground" : "size-3.5"} />
        </button>
        <Badge
          variant={agent.status === "active" ? "success" : agent.status === "draft" ? "neutral" : "warning"}
          dot
          className="hidden md:inline-flex"
        >
          {agent.status === "active" ? "Live" : agent.status === "draft" ? "Draft" : "Paused"}
        </Badge>
      </div>

      <div className="flex shrink-0 items-center gap-1.5">
        <Button
          variant="ghost"
          size="sm"
          className="hidden xl:inline-flex"
          onClick={() => setVarsOpen(true)}
        >
          <Variable className="size-3.5" /> Vars
          <span className="ml-0.5 rounded bg-surface-strong px-1 font-mono text-[9px]">
            {variables.length}
          </span>
        </Button>
        <Button variant="secondary" size="sm" onClick={openPreview}>
          <PhoneCall className="size-3.5" />
          <span className="hidden sm:inline">Preview</span>
        </Button>
        <Button variant="architect" size="sm" asChild className="hidden md:inline-flex">
          <Link href={`/agents/${agent.id}/architect`}>
            <Compass className="size-3.5 text-[#6d4aff]" />
            <span className="hidden xl:inline">Build with Architect</span>
            <span className="xl:hidden">Architect</span>
          </Link>
        </Button>
        <div className="flex">
          <Button
            variant="primary"
            size="sm"
            className="rounded-r-none pr-2.5"
            onClick={() =>
              toast.success("Published to production", {
                description: "Mock deploy · Pipecat workers will be versioned per release.",
              })
            }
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
                onSelect={() =>
                  toast.success("Published to production", {
                    description: "Version v12 is now live.",
                  })
                }
              >
                Publish to production
              </DropdownMenuItem>
              <DropdownMenuItem
                onSelect={() =>
                  toast.success("Draft saved", {
                    description: "No changes were deployed.",
                  })
                }
              >
                Save draft only
              </DropdownMenuItem>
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

      <Dialog open={varsOpen} onOpenChange={setVarsOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Dynamic variables</DialogTitle>
            <DialogDescription>
              Reference these values in prompts and first messages with{" "}
              <code className="rounded bg-surface-subtle px-1 py-0.5 font-mono text-[10px]">
                {"{{variable}}"}
              </code>
              .
            </DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-3">
            {variables.map((variable, index) => (
              <div
                key={variable.key}
                className="grid grid-cols-[1fr_1fr_auto] items-center gap-2"
              >
                <Input
                  value={variable.key}
                  onChange={(event) => {
                    const next = [...variables];
                    next[index] = { ...next[index], key: event.target.value };
                    setVariables(next);
                  }}
                  className="font-mono text-xs"
                />
                <Input
                  value={variable.value}
                  onChange={(event) => {
                    const next = [...variables];
                    next[index] = { ...next[index], value: event.target.value };
                    setVariables(next);
                  }}
                  className="text-xs"
                />
                <Button
                  variant="ghost"
                  size="icon-sm"
                  disabled={variable.system}
                  onClick={() =>
                    setVariables((current) => current.filter((_, i) => i !== index))
                  }
                >
                  ×
                </Button>
              </div>
            ))}
            <Button
              variant="secondary"
              size="sm"
              onClick={() =>
                setVariables((current) => [
                  ...current,
                  { key: "new_variable", value: "", system: false },
                ])
              }
            >
              <Plus className="size-3.5" /> Add variable
            </Button>
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              <span className="font-medium text-foreground">current_date</span> is resolved by
              the runtime at call time. Other variables can be passed through the web widget,
              phone webhook, or API.
            </p>
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setVarsOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                setVarsOpen(false);
                toast.success("Variables saved");
              }}
            >
              Save variables
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </header>
  );
}
