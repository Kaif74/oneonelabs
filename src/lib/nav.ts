import {
  Activity,
  AudioLines,
  BarChart3,
  BookOpen,
  Bot,
  ClipboardList,
  Compass,
  FlaskConical,
  GitBranch,
  Home,
  LayoutDashboard,
  ListChecks,
  MessageCircle,
  MessageSquare,
  MoreHorizontal,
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
  CircleAlert,
  type LucideIcon,
} from "lucide-react";
import { agents } from "./mock-data";

export interface NavItem {
  label: string;
  href: string;
  icon: LucideIcon;
  badge?: string;
  exact?: boolean;
}

export interface NavSection {
  label?: string;
  action?: "add-agent";
  items: NavItem[];
}

export const workspaceNav: NavSection[] = [
  {
    items: [
      { label: "Home", href: "/", icon: Home, exact: true },
      { label: "Architect", href: "/architect", icon: Compass, badge: "Alpha" },
      { label: "Issues", href: "/issues", icon: CircleAlert },
    ],
  },
  {
    label: "Agents",
    action: "add-agent",
    items: [
      ...agents.slice(0, 2).map((agent) => ({
        label: agent.name,
        href: `/agents/${agent.id}`,
        icon: Bot,
        exact: true,
      })),
      { label: "All agents", href: "/agents", icon: MoreHorizontal, exact: true },
    ],
  },
  {
    label: "Configure",
    items: [
      { label: "Knowledge Base", href: "/knowledge-base", icon: BookOpen },
      { label: "Tools", href: "/tools", icon: Wrench },
      { label: "Integrations", href: "/integrations", icon: Plug },
      { label: "Voices", href: "/voices", icon: AudioLines },
    ],
  },
  {
    label: "Monitor",
    items: [
      { label: "Conversations", href: "/conversations", icon: MessageSquare },
      { label: "Users", href: "/users", icon: Users },
      { label: "Tests", href: "/tests", icon: FlaskConical },
    ],
  },
  {
    label: "Deploy",
    items: [
      { label: "Channels", href: "/channels", icon: Radio },
      { label: "Phone Numbers", href: "/phone-numbers", icon: Phone },
      { label: "WhatsApp", href: "/whatsapp", icon: MessageCircle },
      { label: "Outbound", href: "/outbound", icon: PhoneOutgoing },
    ],
  },
];

export const workspaceFooterNav: NavItem[] = [
  { label: "Settings", href: "/settings", icon: Settings },
];

export function agentNav(agentId: string): NavSection[] {
  const base = `/agents/${agentId}`;
  return [
    {
      label: "Overview",
      items: [
        { label: "Spotlight", href: base, icon: Sparkles, exact: true },
        { label: "Dashboards", href: `${base}/dashboards`, icon: LayoutDashboard },
        { label: "Architect", href: `${base}/architect`, icon: Compass, badge: "Alpha" },
        { label: "Issues", href: `${base}/issues`, icon: CircleAlert },
      ],
    },
    {
      label: "Configure",
      items: [
        { label: "Agent", href: `${base}/agent`, icon: Bot },
        { label: "Procedures", href: `${base}/procedures`, icon: ClipboardList },
        { label: "Workflow", href: `${base}/workflow`, icon: Workflow },
        { label: "Version Control", href: `${base}/versions`, icon: GitBranch },
        { label: "Knowledge Base", href: `${base}/knowledge-base`, icon: BookOpen },
        { label: "Analysis", href: `${base}/analysis`, icon: BarChart3 },
        { label: "Tools", href: `${base}/tools`, icon: Wrench },
        { label: "Guardrails", href: `${base}/guardrails`, icon: ShieldCheck },
        { label: "Settings", href: `${base}/settings`, icon: Settings },
      ],
    },
    {
      label: "Monitor",
      items: [
        { label: "Conversations", href: `${base}/conversations`, icon: MessageSquare },
        { label: "Tests", href: `${base}/tests`, icon: FlaskConical },
        { label: "Users", href: `${base}/users`, icon: Users },
      ],
    },
  ];
}

export const settingsNav: NavItem[] = [];
