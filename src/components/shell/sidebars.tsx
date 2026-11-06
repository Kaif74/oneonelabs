"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { ChevronDown, Star } from "lucide-react";
import { cn } from "@/lib/utils";
import { agentNav, workspaceFooterNav, workspaceNavWithAgents } from "@/lib/nav";
import type { Agent } from "@/lib/types";
import type { AuthSession } from "@/lib/auth-types";
import { AgentAvatar, BrandMark } from "@/components/common/agent-avatar";
import { Badge } from "@/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { CommandMenuButton } from "./command-menu";
import { CreateAgentButton } from "@/components/agents/create-agent-dialog";
import { WorkspaceSwitcher } from "./workspace-switcher";

function isActivePath(pathname: string, href: string, exact?: boolean) {
  if (exact || href === "/") return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function GlobalSidebarContent({
  onNavigate,
  session,
  agents,
}: {
  onNavigate?: () => void;
  session: AuthSession;
  agents: Agent[];
}) {
  const pathname = usePathname();

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-14 shrink-0 items-center gap-2 px-4">
        <Link href="/" className="flex items-center gap-2" onClick={onNavigate}>
          <BrandMark />
          <span className="text-[13px] font-semibold tracking-[-0.02em]">
            OneOne<span className="ml-1 font-normal text-muted-foreground">Labs</span>
          </span>
        </Link>
      </div>
      <div className="px-3 pb-3">
        <CommandMenuButton />
      </div>
      <nav className="no-scrollbar flex-1 overflow-y-auto px-3 pb-4">
        {workspaceNavWithAgents(agents).map((section, sectionIndex) => (
          <div key={section.label ?? `section-${sectionIndex}`} className="mb-4">
            {section.label ? (
              <div className="mb-1 flex h-6 items-center justify-between px-2">
                <span className="text-[10px] font-semibold uppercase tracking-[0.08em] text-subtle-foreground">
                  {section.label}
                </span>
                {section.action === "add-agent" ? (
                  <CreateAgentButton
                    variant="icon"
                    className="size-5 text-subtle-foreground hover:bg-surface-strong hover:text-foreground"
                  />
                ) : null}
              </div>
            ) : null}
            <div className="space-y-0.5">
              {section.items.map((item) => {
                const active = isActivePath(pathname, item.href, item.exact);
                const agent = item.href.startsWith("/agents/")
                  ? agents.find((entry) => item.href === `/agents/${entry.id}`)
                  : undefined;
                const Icon = item.icon;
                return (
                  <Link
                    key={`${item.label}-${item.href}`}
                    href={item.href}
                    onClick={onNavigate}
                    className={cn(
                      "group flex h-[30px] items-center gap-2 rounded-md px-2 text-xs transition-colors",
                      active
                        ? "bg-[#eae9e5] font-medium text-foreground"
                        : "text-muted-foreground hover:bg-[#efeeeb] hover:text-foreground"
                    )}
                  >
                    {agent ? (
                      <AgentAvatar
                        initials={agent.initials}
                        color={agent.color}
                        size="xs"
                        className="shrink-0"
                      />
                    ) : (
                      <Icon
                        className={cn(
                          "size-3.5 shrink-0",
                          active ? "text-foreground" : "text-muted-foreground"
                        )}
                      />
                    )}
                    <span className="min-w-0 flex-1 truncate">{item.label}</span>
                    {item.badge ? (
                      <Badge
                        variant="warning"
                        className="h-4 px-1 text-[9px] uppercase tracking-wide"
                      >
                        {item.badge}
                      </Badge>
                    ) : null}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>
      <div className="mt-auto border-t border-border px-3 py-3">
        <div className="space-y-0.5 pb-2">
          {workspaceFooterNav.map((item) => {
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={onNavigate}
                className={cn(
                  "flex h-[30px] items-center gap-2 rounded-md px-2 text-xs transition-colors",
                  isActivePath(pathname, item.href)
                    ? "bg-[#eae9e5] font-medium text-foreground"
                    : "text-muted-foreground hover:bg-[#efeeeb] hover:text-foreground"
                )}
              >
                <Icon className="size-3.5" />
                {item.label}
              </Link>
            );
          })}
        </div>
        <WorkspaceSwitcher session={session} onNavigate={onNavigate} />
      </div>
    </div>
  );
}

export function GlobalSidebar({ session, agents }: { session: AuthSession; agents: Agent[] }) {
  return (
    <aside className="fixed inset-y-0 left-0 z-30 hidden w-[248px] border-r border-border bg-[#f7f7f5] lg:block">
      <GlobalSidebarContent session={session} agents={agents} />
    </aside>
  );
}

export function AgentSidebarContent({
  agentId,
  onNavigate,
  session,
  agents,
  agent,
}: {
  agentId: string;
  onNavigate?: () => void;
  session: AuthSession;
  agents: Agent[];
  agent: Agent;
}) {
  const pathname = usePathname();
  const sections = agentNav(agent.id);

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-14 shrink-0 items-center gap-2 px-4">
        <Link href="/" className="flex items-center gap-2" onClick={onNavigate}>
          <BrandMark />
          <span className="text-[13px] font-semibold tracking-[-0.02em]">
            OneOne<span className="ml-1 font-normal text-muted-foreground">Labs</span>
          </span>
        </Link>
      </div>
      <div className="px-3 pb-2">
        <CommandMenuButton />
      </div>
      <div className="px-3 pb-3">
        <Link
          href="/"
          onClick={onNavigate}
          className="mb-2 flex items-center gap-1 px-1 text-[10px] font-medium text-muted-foreground transition hover:text-foreground"
        >
          <span className="text-sm leading-none">‹</span> Back to workspace
        </Link>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="flex w-full items-center gap-2 rounded-lg border border-border bg-surface px-2 py-1.5 text-left shadow-[0_1px_1px_rgba(20,20,19,0.02)] transition hover:border-border-strong"
            >
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="sm"
                status={agent.status}
              />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[11px] font-medium">{agent.name}</span>
                <span className="flex items-center gap-1 text-[10px] text-muted-foreground">
                  <span className="size-1.5 rounded-full bg-success" /> Main
                </span>
              </span>
              <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-[248px]">
            <DropdownMenuLabel>Agents</DropdownMenuLabel>
            {agents.map((entry) => (
              <DropdownMenuItem key={entry.id} asChild>
                <Link href={`/agents/${entry.id}`} onClick={onNavigate} className="gap-2">
                  <AgentAvatar
                    initials={entry.initials}
                    color={entry.color}
                    size="xs"
                    status={entry.status}
                  />
                  <span className="min-w-0 flex-1 truncate">{entry.name}</span>
                  {entry.id === agent.id ? (
                    <span className="size-1.5 rounded-full bg-success" />
                  ) : null}
                </Link>
              </DropdownMenuItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild>
              <Link href="/agents" onClick={onNavigate}>
                All agents
              </Link>
            </DropdownMenuItem>
            <CreateAgentButton variant="menu-item" />
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <nav className="no-scrollbar flex-1 overflow-y-auto px-3 pb-4">
        {sections.map((section) => (
          <div key={section.label} className="mb-4">
            <div className="mb-1 flex h-6 items-center px-2 text-[10px] font-semibold uppercase tracking-[0.08em] text-subtle-foreground">
              {section.label}
            </div>
            <div className="space-y-0.5">
              {section.items.map((item) => {
                const active = isActivePath(pathname, item.href, item.exact);
                const Icon = item.icon;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={onNavigate}
                    className={cn(
                      "flex h-[30px] items-center gap-2 rounded-md px-2 text-xs transition-colors",
                      active
                        ? "bg-[#eae9e5] font-medium text-foreground"
                        : "text-muted-foreground hover:bg-[#efeeeb] hover:text-foreground"
                    )}
                  >
                    <Icon className="size-3.5 shrink-0" />
                    <span className="flex-1 truncate">{item.label}</span>
                    {item.badge ? (
                      <Badge
                        variant="warning"
                        className="h-4 px-1 text-[9px] uppercase tracking-wide"
                      >
                        {item.badge}
                      </Badge>
                    ) : null}
                  </Link>
                );
              })}
            </div>
          </div>
        ))}
      </nav>
      <div className="mt-auto border-t border-border px-3 py-3">
        <div className="mb-2">
          <WorkspaceSwitcher session={session} onNavigate={onNavigate} compact />
        </div>
        <div className="rounded-lg border border-border bg-surface p-2.5">
          <div className="flex items-center justify-between">
            <span className="text-[10px] font-medium text-muted-foreground">Monthly usage</span>
            <span className="font-mono text-[10px] text-foreground">41%</span>
          </div>
          <div className="mt-2 h-1 overflow-hidden rounded-full bg-surface-strong">
            <div className="h-full w-[41%] rounded-full bg-foreground" />
          </div>
          <div className="mt-1.5 flex items-center justify-between text-[9px] text-subtle-foreground">
            <span>4,120 / 10,000 min</span>
            <Star className="size-2.5" />
          </div>
        </div>
      </div>
    </div>
  );
}

export function AgentSidebar({
  agentId,
  session,
  agents,
  agent,
}: {
  agentId: string;
  session: AuthSession;
  agents: Agent[];
  agent: Agent;
}) {
  return (
    <aside className="fixed inset-y-0 left-0 z-30 hidden w-[248px] border-r border-border bg-[#f7f7f5] lg:block">
      <AgentSidebarContent agentId={agentId} session={session} agents={agents} agent={agent} />
    </aside>
  );
}
