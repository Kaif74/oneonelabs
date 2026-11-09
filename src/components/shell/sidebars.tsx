"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Bot, ChevronDown } from "lucide-react";
import { useAppShellMobile } from "@astryxdesign/core/AppShell";
import {
  SideNav,
  SideNavHeading,
  SideNavItem,
  SideNavSection,
} from "@astryxdesign/core/SideNav";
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

function useNavigateAway() {
  const { closeMobileNav } = useAppShellMobile();
  return () => closeMobileNav();
}

export function GlobalSidebarContent({
  session,
  agents,
}: {
  onNavigate?: () => void;
  session: AuthSession;
  agents: Agent[];
}) {
  const pathname = usePathname();
  const navigate = useNavigateAway();

  return (
    <SideNav
      collapsible
      header={
        <SideNavHeading
          heading="OneOne Labs"
          icon={<BrandMark className="size-5" />}
          headingHref="/"
          subheading="Workspace"
        />
      }
      topContent={<CommandMenuButton />}
      footer={
        <div className="space-y-1">
          {workspaceFooterNav.map((item) => (
            <SideNavItem
              key={item.href}
              label={item.label}
              icon={item.icon}
              href={item.href}
              isSelected={isActivePath(pathname, item.href)}
              onClick={navigate}
            />
          ))}
          <div className="pt-1">
            <WorkspaceSwitcher session={session} onNavigate={navigate} />
          </div>
        </div>
      }
    >
      {workspaceNavWithAgents(agents).map((section, sectionIndex) => (
        <SideNavSection
          key={section.label ?? `section-${sectionIndex}`}
          title={section.label ?? "Workspace"}
          isHeaderHidden={!section.label}
          endContent={
            section.action === "add-agent" ? (
              <CreateAgentButton variant="icon" />
            ) : undefined
          }
        >
          {section.items.map((item) => {
            const agent = item.href.startsWith("/agents/")
              ? agents.find((entry) => item.href === `/agents/${entry.id}`)
              : undefined;
            return (
              <SideNavItem
                key={`${item.label}-${item.href}`}
                label={item.label}
                icon={agent ? Bot : item.icon}
                href={item.href}
                isSelected={isActivePath(pathname, item.href, item.exact)}
                onClick={navigate}
                endContent={
                  item.badge ? (
                    <Badge variant="warning" className="h-4 px-1 text-[9px] uppercase tracking-wide">
                      {item.badge}
                    </Badge>
                  ) : undefined
                }
              />
            );
          })}
        </SideNavSection>
      ))}
    </SideNav>
  );
}

export function GlobalSidebar({ session, agents }: { session: AuthSession; agents: Agent[] }) {
  return <GlobalSidebarContent session={session} agents={agents} />;
}

export function AgentSidebarContent({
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
  const navigate = useNavigateAway();

  return (
    <SideNav
      collapsible
      header={
        <SideNavHeading
          heading={agent.name}
          icon={<AgentAvatar initials={agent.initials} color={agent.color} size="xs" />}
          headingHref={`/agents/${agent.id}`}
          superheading="OneOne Labs"
          superheadingHref="/"
          subheading="Agent workspace"
        />
      }
      topContent={
        <div className="space-y-2">
          <CommandMenuButton />
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                className="flex w-full items-center gap-2 rounded-lg border border-border bg-surface px-2 py-1.5 text-left text-xs transition hover:border-border-strong"
              >
                <AgentAvatar
                  initials={agent.initials}
                  color={agent.color}
                  size="xs"
                  status={agent.status}
                />
                <span className="min-w-0 flex-1 truncate font-medium">{agent.name}</span>
                <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="w-[248px]">
              <DropdownMenuLabel>Agents</DropdownMenuLabel>
              {agents.map((entry) => (
                <DropdownMenuItem key={entry.id} asChild>
                  <Link href={`/agents/${entry.id}`} onClick={navigate} className="gap-2">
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
                <Link href="/agents" onClick={navigate}>
                  All agents
                </Link>
              </DropdownMenuItem>
              <CreateAgentButton variant="menu-item" />
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      }
      footer={<WorkspaceSwitcher session={session} onNavigate={navigate} compact />}
    >
      {sections.map((section) => (
        <SideNavSection key={section.label} title={section.label ?? "Agent"}>
          {section.items.map((item) => (
            <SideNavItem
              key={item.href}
              label={item.label}
              icon={item.icon}
              href={item.href}
              isSelected={isActivePath(pathname, item.href, item.exact)}
              onClick={navigate}
              endContent={
                item.badge ? (
                  <Badge variant="warning" className="h-4 px-1 text-[9px] uppercase tracking-wide">
                    {item.badge}
                  </Badge>
                ) : undefined
              }
            />
          ))}
        </SideNavSection>
      ))}
    </SideNav>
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
    <AgentSidebarContent
      agentId={agentId}
      session={session}
      agents={agents}
      agent={agent}
    />
  );
}
