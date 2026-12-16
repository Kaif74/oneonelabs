import {
  AudioLines,
  BarChart3,
  BookOpen,
  Bot,
  CircleAlert,
  ClipboardList,
  Code2,
  FlaskConical,
  GitBranch,
  Home,
  KeyRound,
  LayoutDashboard,
  MessageSquare,
  Phone,
  PhoneOutgoing,
  Plug,
  Radio,
  Settings,
  ShieldCheck,
  Sparkles,
  Users,
  Workflow,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import type { AgentDirectoryEntry } from "./types";

export interface NavItem {
  label: string;
  href: string;
  icon: LucideIcon;
  exact?: boolean;
  agent?: AgentDirectoryEntry;
}

export interface NavSection {
  label: string;
  action?: "add-agent";
  items: NavItem[];
}

const workspaceBaseNav: NavSection[] = [
  {
    label: "Workspace",
    items: [
      { label: "Overview", href: "/", icon: Home, exact: true },
      { label: "Agents", href: "/agents", icon: Bot, exact: true },
    ],
  },
  {
    label: "Operate",
    items: [
      { label: "Conversations", href: "/conversations", icon: MessageSquare },
      { label: "Campaigns", href: "/outbound", icon: PhoneOutgoing },
      { label: "Phone numbers", href: "/phone-numbers", icon: Phone },
      { label: "Channels", href: "/channels", icon: Radio },
      { label: "Issues", href: "/issues", icon: CircleAlert },
      { label: "Users", href: "/users", icon: Users },
    ],
  },
  {
    label: "Resources",
    items: [
      { label: "Knowledge base", href: "/knowledge-base", icon: BookOpen },
      { label: "Tests", href: "/tests", icon: FlaskConical },
      { label: "Tools", href: "/tools", icon: Wrench },
      { label: "Voices", href: "/voices", icon: AudioLines },
    ],
  },
  {
    label: "Configure",
    items: [
      { label: "Integrations", href: "/integrations", icon: Plug },
      { label: "Providers", href: "/settings?section=providers", icon: KeyRound },
      { label: "Developers", href: "/developers", icon: Code2 },
      { label: "Settings", href: "/settings", icon: Settings },
    ],
  },
];

export function workspaceNavWithAgents(agents: AgentDirectoryEntry[]): NavSection[] {
  const quickAccess: NavSection = {
    label: "Agent shortcuts",
    action: "add-agent",
    items: agents.slice(0, 2).map((agent) => ({
      label: agent.name,
      href: "/agents/" + encodeURIComponent(agent.id),
      icon: Bot,
      exact: true,
      agent,
    })),
  };
  return [workspaceBaseNav[0], quickAccess, ...workspaceBaseNav.slice(1)];
}

export function agentNav(agentId: string): NavSection[] {
  const base = "/agents/" + encodeURIComponent(agentId);
  return [
    {
      label: "Overview",
      items: [
        { label: "Spotlight", href: base, icon: Sparkles, exact: true },
        { label: "Dashboards", href: base + "/dashboards", icon: LayoutDashboard },
        { label: "Issues", href: base + "/issues", icon: CircleAlert },
      ],
    },
    {
      label: "Build",
      items: [
        { label: "Agent configuration", href: base + "/agent", icon: Bot },
        { label: "Workflow builder", href: base + "/workflow", icon: Workflow },
        { label: "Version control", href: base + "/versions", icon: GitBranch },
        { label: "Procedures", href: base + "/procedures", icon: ClipboardList },
        { label: "Knowledge base", href: base + "/knowledge-base", icon: BookOpen },
        { label: "Tools", href: base + "/tools", icon: Wrench },
        { label: "Guardrails", href: base + "/guardrails", icon: ShieldCheck },
        { label: "Agent settings", href: base + "/settings", icon: Settings },
      ],
    },
    {
      label: "Review",
      items: [
        { label: "Conversations", href: base + "/conversations", icon: MessageSquare },
        { label: "Tests", href: base + "/tests", icon: FlaskConical },
        { label: "Analysis", href: base + "/analysis", icon: BarChart3 },
        { label: "Users", href: base + "/users", icon: Users },
      ],
    },
  ];
}

export function isCurrentNavItem(item: NavItem, pathname: string, section: string | null) {
  if (item.href === "/settings?section=providers") {
    return pathname === "/settings" && section === "providers";
  }
  if (item.href === "/settings" && section === "providers") return false;
  if (item.exact || item.href === "/") return item.href === pathname;
  return pathname === item.href || pathname.startsWith(item.href + "/");
}

export function workspaceNavTitle(pathname: string, section: string | null) {
  const items = workspaceBaseNav.flatMap((group) => group.items);
  return items.find((item) => isCurrentNavItem(item, pathname, section))?.label
    ?? (pathname === "/whatsapp" ? "WhatsApp" : pathname === "/architect" ? "Architect" : "Workspace");
}
