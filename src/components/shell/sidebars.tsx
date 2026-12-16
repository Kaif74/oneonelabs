"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { ArrowLeft, Check, ChevronDown } from "lucide-react";
import { agentNav, isCurrentNavItem, workspaceNavWithAgents, type NavSection } from "@/lib/nav";
import type { Agent } from "@/lib/types";
import type { AuthSession } from "@/lib/auth-types";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { CreateAgentButton } from "@/components/agents/create-agent-dialog";
import { LinkPending } from "@/components/common/link-pending";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { CommandMenuButton } from "./command-menu";
import { WorkspaceSwitcher } from "./workspace-switcher";
import { useAgentDirectory } from "./agent-directory";

type NavigateHandler = () => void;

function SidebarBrand({ onNavigate }: { onNavigate?: NavigateHandler }) {
  return (
    <div className="app-sidebar-brand">
      <Link href="/" onNavigate={onNavigate} className="app-sidebar-wordmark">
        <Image src="/icon.svg" width={34} height={34} alt="" unoptimized />
        <span>OneOne <span>Labs</span></span>
      </Link>
    </div>
  );
}

function NavigationGroups({
  label,
  sections,
  onNavigate,
}: {
  label: string;
  sections: NavSection[];
  onNavigate?: NavigateHandler;
}) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const section = searchParams.getAll("section").length === 1 ? searchParams.get("section") : null;
  return (
    <nav className="app-nav-groups" aria-label={label} tabIndex={0}>
      {sections.map((group) => (
        <div key={group.label} className="app-nav-group">
          <div className="app-nav-group-label">
            <span>{group.label}</span>
            {group.action === "add-agent" ? (
              <CreateAgentButton variant="icon" className="size-8 shrink-0 text-muted-foreground" />
            ) : null}
          </div>
          {group.items.length ? (
            <ul className="m-0 list-none p-0">
              {group.items.map((item) => {
                const Icon = item.icon;
                return (
                  <li key={item.href}>
                    <Link
                      href={item.href}
                      onNavigate={onNavigate}
                      aria-current={isCurrentNavItem(item, pathname, section) ? "page" : undefined}
                      className="app-nav-link"
                      title={item.agent ? item.label : undefined}
                    >
                      <span aria-hidden="true" className="app-nav-icon">
                        {item.agent ? (
                          <AgentAvatar initials={item.agent.initials} color={item.agent.color} size="xs" />
                        ) : (
                          <Icon className="size-4" />
                        )}
                      </span>
                      <span className="min-w-0 flex-1 truncate">{item.label}</span>
                      <LinkPending />
                    </Link>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="app-nav-empty">Agents you create will appear here.</p>
          )}
        </div>
      ))}
    </nav>
  );
}

export function GlobalSidebarContent({
  onNavigate,
  onOpenSearch,
  session,
}: {
  onNavigate?: NavigateHandler;
  onOpenSearch?: () => void;
  session: AuthSession;
}) {
  const agents = useAgentDirectory();

  return (
    <div className="app-sidebar-inner">
      <SidebarBrand onNavigate={onNavigate} />
      <div className="app-sidebar-context">
        <WorkspaceSwitcher session={session} onNavigate={onNavigate} />
        <CommandMenuButton onOpen={onOpenSearch} />
      </div>
      <NavigationGroups
        label="Workspace navigation"
        sections={workspaceNavWithAgents(agents)}
        onNavigate={onNavigate}
      />
    </div>
  );
}

export function GlobalSidebar({ session }: { session: AuthSession }) {
  return (
    <aside className="app-sidebar" aria-label="Workspace sidebar">
      <GlobalSidebarContent session={session} />
    </aside>
  );
}

type AgentSidebarProps = {
  agent: Agent;
  session: AuthSession;
  onNavigate?: NavigateHandler;
  onOpenSearch?: () => void;
};

export function AgentSidebarContent({ onNavigate, onOpenSearch, session, agent }: AgentSidebarProps) {
  const agents = useAgentDirectory();

  return (
    <div className="app-sidebar-inner">
      <SidebarBrand onNavigate={onNavigate} />
      <div className="app-sidebar-context">
        <WorkspaceSwitcher session={session} onNavigate={onNavigate} compact />
        <CommandMenuButton onOpen={onOpenSearch} />
        <Link
          href="/agents"
          onNavigate={onNavigate}
          className="flex min-h-9 items-center gap-2 rounded-md px-2 text-xs font-medium text-muted-foreground hover:bg-surface-strong hover:text-foreground"
        >
          <ArrowLeft aria-hidden="true" className="size-4" /> All agents
        </Link>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button type="button" className="app-sidebar-select" aria-label={"Switch agent, current agent " + agent.name}>
              <span aria-hidden="true">
                <AgentAvatar
                  initials={agent.initials}
                  color={agent.color}
                  size="sm"
                  status={agent.status}
                />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate font-semibold">{agent.name}</span>
                <span className="block text-[11px] text-muted-foreground">Agent workspace</span>
              </span>
              <ChevronDown aria-hidden="true" className="size-4 shrink-0" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-60">
            <DropdownMenuLabel>Agents</DropdownMenuLabel>
            {agents.map((entry) => (
              <DropdownMenuItem key={entry.id} asChild>
                <Link href={"/agents/" + encodeURIComponent(entry.id)} onNavigate={onNavigate} className="gap-2">
                  <span aria-hidden="true">
                    <AgentAvatar initials={entry.initials} color={entry.color} size="xs" status={entry.status} />
                  </span>
                  <span className="min-w-0 flex-1 truncate">{entry.name}</span>
                  {entry.id === agent.id ? <Check aria-label="Current agent" className="size-4" /> : null}
                </Link>
              </DropdownMenuItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild>
              <Link href="/agents" onNavigate={onNavigate}>All agents</Link>
            </DropdownMenuItem>
            <CreateAgentButton variant="menu-item" />
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      <NavigationGroups label="Agent navigation" sections={agentNav(agent.id)} onNavigate={onNavigate} />
    </div>
  );
}

export function AgentSidebar({ session, agent }: AgentSidebarProps) {
  return (
    <aside className="app-sidebar" aria-label="Agent sidebar">
      <AgentSidebarContent session={session} agent={agent} />
    </aside>
  );
}
