"use client";

import * as React from "react";
import {
  ArrowUpRight,
  Bell,
  Building2,
  Check,
  Copy,
  CreditCard,
  Database,
  Download,
  ExternalLink,
  Fingerprint,
  Gauge,
  Globe2,
  KeyRound,
  Lock,
  Mail,
  MoreHorizontal,
  Plus,
  Search,
  ShieldCheck,
  Trash2,
  Users,
  Webhook,
} from "lucide-react";
import { toast } from "sonner";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Field, Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { workspace } from "@/lib/mock-data";
import {
  createWebhookEndpoint,
  deleteWebhookEndpoint,
  getWebhookSigningSecret,
  getWebhookStats,
  listWebhookDeliveries,
  listWebhookEndpoints,
  listWebhookEvents,
  rotateWebhookSigningSecret,
  testWebhookEndpoint,
  updateWebhookEndpoint,
} from "@/lib/oneone-api";
import {
  createApiKey as createAuthApiKey,
  inviteMember,
  listApiKeys as listAuthApiKeys,
  listMembers as listAuthMembers,
  removeMember,
  revokeApiKey,
  updateMemberRole,
  AuthApiError,
  type AuthApiKey,
  type AuthMember,
} from "@/lib/oneone-auth";
import type {
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEventInfo,
  WebhookStats,
} from "@/lib/types";
import { cn } from "@/lib/utils";

type SectionId =
  | "general"
  | "members"
  | "billing"
  | "api-keys"
  | "webhooks"
  | "compliance"
  | "limits";

const sections: {
  id: SectionId;
  label: string;
  icon: typeof Building2;
  group: string;
}[] = [
  { id: "general", label: "General", icon: Building2, group: "Workspace" },
  { id: "members", label: "Members", icon: Users, group: "Workspace" },
  { id: "billing", label: "Billing & usage", icon: CreditCard, group: "Workspace" },
  { id: "api-keys", label: "API keys", icon: KeyRound, group: "Developers" },
  { id: "webhooks", label: "Webhooks", icon: Webhook, group: "Developers" },
  { id: "compliance", label: "Data & compliance", icon: ShieldCheck, group: "Security" },
  { id: "limits", label: "Limits & alerts", icon: Gauge, group: "Security" },
];

export function SettingsView() {
  const [active, setActive] = React.useState<SectionId>("general");

  const groups = Array.from(new Set(sections.map((section) => section.group)));

  return (
    <PageShell>
      <PageHeader
        title="Settings"
        description="Manage the workspace, access, billing, developer credentials, and compliance controls."
      />

      <div className="grid gap-5 lg:grid-cols-[210px_minmax(0,1fr)]">
        <nav className="flex flex-row gap-1 overflow-x-auto lg:flex-col">
          {groups.map((group) => (
            <div key={group} className="contents lg:block">
              <div className="hidden px-2 pb-1 pt-3 text-[9px] font-medium uppercase tracking-[0.08em] text-subtle-foreground first:pt-0 lg:block">
                {group}
              </div>
              {sections
                .filter((section) => section.group === group)
                .map((section) => {
                  const Icon = section.icon;
                  return (
                    <button
                      key={section.id}
                      type="button"
                      onClick={() => setActive(section.id)}
                      className={cn(
                        "flex h-8 shrink-0 items-center gap-2 rounded-md px-2 text-left text-xs transition",
                        active === section.id
                          ? "bg-surface font-medium text-foreground shadow-[0_1px_2px_rgba(20,20,19,0.05)]"
                          : "text-muted-foreground hover:bg-surface-subtle hover:text-foreground"
                      )}
                    >
                      <Icon className="size-3.5" />
                      {section.label}
                    </button>
                  );
                })}
            </div>
          ))}
        </nav>

        <div className="min-w-0">
          {active === "general" ? <GeneralSettings /> : null}
          {active === "members" ? <MembersSettings /> : null}
          {active === "billing" ? <BillingSettings /> : null}
          {active === "api-keys" ? <ApiKeysSettings /> : null}
          {active === "webhooks" ? <WebhooksSettings /> : null}
          {active === "compliance" ? <ComplianceSettings /> : null}
          {active === "limits" ? <LimitsSettings /> : null}
        </div>
      </div>
    </PageShell>
  );
}

function Panel({
  title,
  description,
  children,
  footer,
}: {
  title: string;
  description: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
}) {
  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>{title}</CardTitle>
          <CardDescription>{description}</CardDescription>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">{children}</CardContent>
      {footer ? (
        <div className="flex items-center justify-end gap-2 border-t border-border px-5 py-3">
          {footer}
        </div>
      ) : null}
    </Card>
  );
}

function GeneralSettings() {
  const [name, setName] = React.useState(workspace.name);
  const [slug, setSlug] = React.useState("inni-workspace");
  const [timezone, setTimezone] = React.useState("asia-kolkata");
  const [language, setLanguage] = React.useState("en");

  return (
    <div className="space-y-4">
      <Panel
        title="Workspace profile"
        description="Shown to teammates, in billing, and on shared conversation links."
        footer={
          <Button variant="primary" size="sm" onClick={() => toast.success("Workspace updated")}>
            Save changes
          </Button>
        }
      >
        <div className="flex items-center gap-4">
          <span className="grid size-14 place-items-center rounded-xl bg-[linear-gradient(145deg,#f4eeff,#e5d9ff)] text-lg font-semibold text-[#6d3fc0]">
            OO
          </span>
          <div>
            <Button variant="secondary" size="sm" onClick={() => toast("Logo upload is mocked")}>
              Upload logo
            </Button>
            <p className="mt-1 text-[10px] text-subtle-foreground">PNG or SVG · up to 2 MB</p>
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Workspace name">
            <Input value={name} onChange={(event) => setName(event.target.value)} />
          </Field>
          <Field label="Workspace URL">
            <div className="flex items-center gap-1 rounded-lg border border-border bg-surface px-2.5">
              <span className="shrink-0 text-[11px] text-subtle-foreground">oneone.dev/</span>
              <input
                value={slug}
                onChange={(event) => setSlug(event.target.value)}
                className="h-8 w-full bg-transparent text-xs outline-none"
              />
            </div>
          </Field>
          <Field label="Default timezone">
            <Select value={timezone} onValueChange={setTimezone}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="asia-kolkata">Asia/Kolkata · UTC+5:30</SelectItem>
                <SelectItem value="utc">UTC</SelectItem>
                <SelectItem value="america-new-york">America/New_York</SelectItem>
                <SelectItem value="europe-london">Europe/London</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Default agent language">
            <Select value={language} onValueChange={setLanguage}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="en">English</SelectItem>
                <SelectItem value="es">Spanish</SelectItem>
                <SelectItem value="fr">French</SelectItem>
                <SelectItem value="hi">Hindi</SelectItem>
                <SelectItem value="multi">Multilingual</SelectItem>
              </SelectContent>
            </Select>
          </Field>
        </div>
      </Panel>

      <Panel
        title="Data residency"
        description="Where conversation data and embeddings are stored at rest."
        footer={
          <Button variant="secondary" size="sm" onClick={() => toast("Live migration is not available in the prototype")}>
            Request migration
          </Button>
        }
      >
        <div className="grid gap-2 sm:grid-cols-2">
          {[
            { id: "us", label: "United States", detail: "us-east-1 · default", active: true },
            { id: "eu", label: "European Union", detail: "eu-west-1 · GDPR", active: false },
          ].map((region) => (
            <button
              key={region.id}
              type="button"
              onClick={() => toast(region.active ? "Current region" : "Region migration requested (mock)")}
              className={cn(
                "flex items-start gap-2.5 rounded-lg border p-3 text-left transition",
                region.active ? "border-foreground/30 bg-surface-subtle" : "border-border hover:border-border-strong"
              )}
            >
              <Globe2 className="mt-0.5 size-4 text-muted-foreground" />
              <div className="flex-1">
                <div className="flex items-center gap-2 text-[11px] font-medium">
                  {region.label}
                  {region.active ? <Check className="size-3 text-success" /> : null}
                </div>
                <div className="text-[10px] text-muted-foreground">{region.detail}</div>
              </div>
            </button>
          ))}
        </div>
      </Panel>

      <Panel
        title="Danger zone"
        description="Irreversible actions for this workspace."
      >
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-danger/25 bg-danger-soft/40 px-3 py-3">
          <div>
            <div className="text-[11px] font-medium">Delete workspace</div>
            <div className="text-[10px] text-muted-foreground">
              Permanently removes agents, conversations, and credentials.
            </div>
          </div>
          <Button
            variant="danger"
            size="sm"
            onClick={() => toast.error("Deletion is disabled in the prototype")}
          >
            Delete workspace
          </Button>
        </div>
      </Panel>
    </div>
  );
}

interface Member {
  id: string;
  name: string;
  email: string;
  initials: string;
  role: "Owner" | "Admin" | "Editor" | "Viewer";
  status: "active" | "invited";
  lastActive: string;
}

const initialMembers: Member[] = [
  { id: "m1", name: "Inni", email: "inni@oneone.dev", initials: "IN", role: "Owner", status: "active", lastActive: "Just now" },
  { id: "m2", name: "Maya Chen", email: "maya@oneone.dev", initials: "MC", role: "Admin", status: "active", lastActive: "12 min ago" },
  { id: "m3", name: "Theo Martin", email: "theo@oneone.dev", initials: "TM", role: "Editor", status: "active", lastActive: "2 hours ago" },
  { id: "m4", name: "Sara Okafor", email: "sara@oneone.dev", initials: "SO", role: "Viewer", status: "active", lastActive: "Yesterday" },
  { id: "m5", name: "dev@acme.com", email: "dev@acme.com", initials: "AC", role: "Editor", status: "invited", lastActive: "Invite sent Oct 24" },
];

const roleStyles: Record<Member["role"], string> = {
  Owner: "bg-[#f4eeff] text-[#6d3fc0]",
  Admin: "bg-info-soft text-info",
  Editor: "bg-success-soft text-success",
  Viewer: "bg-surface-strong text-muted-foreground",
};

const apiRoleToUi: Record<string, Member["role"]> = {
  owner: "Owner",
  admin: "Admin",
  member: "Editor",
  viewer: "Viewer",
};

const uiRoleToApi: Record<Member["role"], string> = {
  Owner: "owner",
  Admin: "admin",
  Editor: "member",
  Viewer: "viewer",
};

function initialsFor(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function timeAgo(value: string | null): string {
  if (!value) return "Never";
  const iso = /(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "Recently";
  const minutes = Math.max(0, Math.round((Date.now() - date.getTime()) / 60_000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.round(hours / 24);
  if (days === 1) return "Yesterday";
  if (days < 7) return `${days} days ago`;
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function memberFromApi(member: AuthMember): Member {
  return {
    id: member.id,
    name: member.name,
    email: member.email,
    initials: initialsFor(member.name),
    role: apiRoleToUi[member.role] ?? "Viewer",
    status: "active",
    lastActive: timeAgo(member.createdAt),
  };
}

function apiKeyFromApi(key: AuthApiKey): ApiKey {
  const scopes =
    key.role === "admin"
      ? ["agents:read", "agents:write", "conversations:write"]
      : key.role === "viewer"
        ? ["agents:read", "conversations:read"]
        : ["agents:read", "agents:write", "tools:invoke"];
  return {
    id: key.id,
    name: key.name,
    prefix: key.prefix,
    created: timeAgo(key.createdAt),
    lastUsed: timeAgo(key.lastUsedAt),
    scopes,
  };
}

function MembersSettings() {
  const [members, setMembers] = React.useState(initialMembers);
  const [query, setQuery] = React.useState("");
  const [inviteOpen, setInviteOpen] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  React.useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const remote = await listAuthMembers();
        if (!cancelled) setMembers(remote.map(memberFromApi));
      } catch {
        // Keep the demo roster when the API is unreachable.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleRoleChange(member: Member, role: Member["role"]) {
    if (busyId) return;
    setBusyId(member.id);
    try {
      const updated = await updateMemberRole(member.id, uiRoleToApi[role]);
      setMembers((current) =>
        current.map((item) => (item.id === member.id ? memberFromApi(updated) : item))
      );
      toast.success(`${member.name} is now ${role}`);
    } catch (error) {
      if (error instanceof AuthApiError) {
        toast.error(error.message);
      } else {
        setMembers((current) =>
          current.map((item) => (item.id === member.id ? { ...item, role } : item))
        );
        toast.success(`${member.name} is now ${role}`);
      }
    } finally {
      setBusyId(null);
    }
  }

  async function handleRemove(member: Member) {
    if (busyId) return;
    setBusyId(member.id);
    try {
      await removeMember(member.id);
      setMembers((current) => current.filter((item) => item.id !== member.id));
      toast.success(`${member.name} removed`);
    } catch (error) {
      if (error instanceof AuthApiError) {
        toast.error(error.message);
      } else {
        setMembers((current) => current.filter((item) => item.id !== member.id));
        toast.success(`${member.name} removed`);
      }
    } finally {
      setBusyId(null);
    }
  }

  async function handleInvite(input: { email: string; role: Member["role"] }) {
    try {
      const created = await inviteMember({
        email: input.email,
        role: uiRoleToApi[input.role],
      });
      setMembers((current) => [...current, memberFromApi(created)]);
      toast.success("Invite sent");
    } catch (error) {
      if (error instanceof AuthApiError) {
        toast.error(error.message);
        return false;
      }
      setMembers((current) => [
        ...current,
        {
          id: `m_${Date.now()}`,
          name: input.email.split("@")[0],
          email: input.email,
          initials: initialsFor(input.email),
          role: input.role,
          status: "invited",
          lastActive: "Invite sent just now",
        },
      ]);
      toast.success("Invite sent");
    }
    setInviteOpen(false);
    return true;
  }

  const filtered = members.filter((member) =>
    `${member.name} ${member.email} ${member.role}`.toLowerCase().includes(query.toLowerCase())
  );

  return (
    <div className="space-y-4">
      <Panel
        title="Members"
        description="People with access to this workspace and their permission level."
        footer={
          <Button variant="primary" size="sm" onClick={() => setInviteOpen(true)}>
            <Plus className="size-3.5" /> Invite member
          </Button>
        }
      >
        <div className="relative max-w-sm">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search members..."
            className="h-8 pl-8 text-xs"
          />
        </div>
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full min-w-[620px] text-left">
            <thead>
              <tr className="border-b border-border bg-surface-subtle/60 text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                <th className="px-3 py-2.5 font-medium">Member</th>
                <th className="px-3 py-2.5 font-medium">Role</th>
                <th className="px-3 py-2.5 font-medium">Status</th>
                <th className="px-3 py-2.5 font-medium">Last active</th>
                <th className="w-10 px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {filtered.map((member) => (
                <tr key={member.id} className="group border-b border-border last:border-0 hover:bg-surface-subtle/50">
                  <td className="px-3 py-2.5">
                    <div className="flex items-center gap-2.5">
                      <span className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-strong text-[9px] font-semibold text-muted-foreground">
                        {member.initials}
                      </span>
                      <div>
                        <div className="text-[11px] font-medium">{member.name}</div>
                        <div className="text-[10px] text-subtle-foreground">{member.email}</div>
                      </div>
                    </div>
                  </td>
                  <td className="px-3 py-2.5">
                    {member.role === "Owner" ? (
                      <Badge className={roleStyles[member.role]}>{member.role}</Badge>
                    ) : (
                      <Select
                        value={member.role}
                        disabled={busyId === member.id}
                        onValueChange={(value) =>
                          void handleRoleChange(member, value as Member["role"])
                        }
                      >
                        <SelectTrigger className="h-7 w-[110px] text-[10px]">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="Admin">Admin</SelectItem>
                          <SelectItem value="Editor">Editor</SelectItem>
                          <SelectItem value="Viewer">Viewer</SelectItem>
                        </SelectContent>
                      </Select>
                    )}
                  </td>
                  <td className="px-3 py-2.5">
                    <Badge variant={member.status === "active" ? "success" : "warning"} dot>
                      {member.status}
                    </Badge>
                  </td>
                  <td className="px-3 py-2.5 text-[10px] text-subtle-foreground">{member.lastActive}</td>
                  <td className="px-3 py-2.5">
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <button
                          type="button"
                          className="grid size-7 place-items-center rounded-md text-muted-foreground opacity-0 transition hover:bg-surface-strong hover:text-foreground group-hover:opacity-100"
                          aria-label="Member actions"
                        >
                          <MoreHorizontal className="size-4" />
                        </button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem onSelect={() => toast("Invite resent")}>
                          <Mail className="size-3.5" /> Resend invite
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => toast(`Copied ${member.email}`)}>
                          <Copy className="size-3.5" /> Copy email
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem
                          destructive
                          disabled={member.role === "Owner" || busyId === member.id}
                          onSelect={(event) => {
                            event.preventDefault();
                            void handleRemove(member);
                          }}
                        >
                          <Trash2 className="size-3.5" /> Remove
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel
        title="Single sign-on"
        description="Enforce SAML SSO and automatic provisioning through your identity provider."
        footer={
          <Button variant="secondary" size="sm" onClick={() => toast("SSO setup wizard is mocked")}>
            Configure SSO
          </Button>
        }
      >
        <div className="flex items-start gap-3 rounded-lg border border-border px-3 py-3">
          <Fingerprint className="mt-0.5 size-4 text-muted-foreground" />
          <div>
            <div className="flex items-center gap-2 text-[11px] font-medium">
              SAML SSO <Badge variant="outline">Scale plan</Badge>
            </div>
            <p className="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">
              Works with Okta, Entra ID, and Google Workspace. Requires a verified domain.
            </p>
          </div>
        </div>
      </Panel>

      <InviteDialog
        open={inviteOpen}
        onOpenChange={setInviteOpen}
        onInvite={handleInvite}
      />
    </div>
  );
}

function InviteDialog({
  open,
  onOpenChange,
  onInvite,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onInvite: (input: { email: string; role: Member["role"] }) => Promise<boolean>;
}) {
  const [email, setEmail] = React.useState("");
  const [role, setRole] = React.useState<Member["role"]>("Editor");
  const [busy, setBusy] = React.useState(false);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Invite a teammate</DialogTitle>
          <DialogDescription>
            They will get access to every agent and conversation in this workspace.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Work email">
            <Input
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="teammate@company.com"
            />
          </Field>
          <Field label="Role">
            <Select value={role} onValueChange={(value) => setRole(value as Member["role"])}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="Admin">Admin · manage workspace</SelectItem>
                <SelectItem value="Editor">Editor · build and publish</SelectItem>
                <SelectItem value="Viewer">Viewer · read only</SelectItem>
              </SelectContent>
            </Select>
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!email.includes("@") || busy}
            onClick={() => {
              if (busy) return;
              setBusy(true);
              void onInvite({ email: email.trim(), role })
                .then((ok) => {
                  if (ok) setEmail("");
                })
                .finally(() => setBusy(false));
            }}
          >
            {busy ? "Sending..." : "Send invite"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function BillingSettings() {
  const usage = [
    { label: "Voice minutes", used: "18,420", limit: "25,000", percent: 74 },
    { label: "LLM tokens", used: "41.2M", limit: "75M", percent: 55 },
    { label: "Knowledge storage", used: "3.4 GB", limit: "10 GB", percent: 34 },
    { label: "Phone numbers", used: "4", limit: "10", percent: 40 },
  ];

  return (
    <div className="space-y-4">
      <Card className="overflow-hidden bg-[linear-gradient(120deg,#fbfaf7,#f8f5ff)]">
        <CardContent className="flex flex-wrap items-start justify-between gap-4 p-5">
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-[15px] font-semibold tracking-[-0.02em]">Scale</h3>
              <Badge variant="purple">Current plan</Badge>
            </div>
            <div className="mt-1 text-[11px] text-muted-foreground">
              $499 / month · renews Nov 12, 2026
            </div>
            <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-muted-foreground">
              {["Unlimited agents", "25k voice minutes", "SSO + audit log", "Priority support"].map(
                (item) => (
                  <span key={item} className="flex items-center gap-1.5">
                    <Check className="size-3 text-success" /> {item}
                  </span>
                )
              )}
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="secondary" size="sm" onClick={() => toast("Plan comparison is mocked")}>
              Compare plans
            </Button>
            <Button variant="primary" size="sm" onClick={() => toast("Upgrade flow is mocked")}>
              Upgrade
            </Button>
          </div>
        </CardContent>
      </Card>

      <Panel
        title="Usage this cycle"
        description="Resets on Nov 12, 2026. Overage is billed at the end of the cycle."
        footer={
          <Button variant="secondary" size="sm" onClick={() => toast("Usage export queued")}>
            <Download className="size-3.5" /> Export usage
          </Button>
        }
      >
        <div className="space-y-4">
          {usage.map((item) => (
            <div key={item.label}>
              <div className="mb-1.5 flex items-center justify-between text-[11px]">
                <span className="font-medium">{item.label}</span>
                <span className="font-mono text-[10px] text-muted-foreground">
                  {item.used} / {item.limit}
                </span>
              </div>
              <div className="h-1.5 overflow-hidden rounded-full bg-surface-strong">
                <div
                  className={cn(
                    "h-full rounded-full",
                    item.percent > 85 ? "bg-warning" : "bg-foreground/40"
                  )}
                  style={{ width: `${item.percent}%` }}
                />
              </div>
            </div>
          ))}
        </div>
      </Panel>

      <Panel
        title="Payment method"
        description="Charged automatically on the renewal date."
        footer={
          <Button variant="secondary" size="sm" onClick={() => toast("Payment portal is mocked")}>
            Update card
          </Button>
        }
      >
        <div className="flex items-center gap-3 rounded-lg border border-border px-3 py-3">
          <span className="grid h-7 w-11 place-items-center rounded bg-[#1a1f71] text-[9px] font-bold tracking-wider text-white">
            VISA
          </span>
          <div className="flex-1">
            <div className="text-[11px] font-medium">Visa ending in 4242</div>
            <div className="text-[10px] text-muted-foreground">Expires 08 / 2029 · Inni</div>
          </div>
          <Badge variant="success" dot>
            Default
          </Badge>
        </div>
        <div className="rounded-lg border border-border">
          <div className="flex items-center justify-between border-b border-border px-3 py-2 text-[10px] font-medium uppercase tracking-[0.06em] text-subtle-foreground">
            <span>Invoices</span>
            <span>Amount</span>
          </div>
          {[
            { date: "Oct 12, 2026", amount: "$499.00" },
            { date: "Sep 12, 2026", amount: "$499.00" },
            { date: "Aug 12, 2026", amount: "$499.00" },
          ].map((invoice) => (
            <div
              key={invoice.date}
              className="flex items-center justify-between border-b border-border px-3 py-2.5 text-[11px] last:border-0"
            >
              <span className="text-muted-foreground">{invoice.date}</span>
              <div className="flex items-center gap-4">
                <span className="font-mono">{invoice.amount}</span>
                <button
                  type="button"
                  onClick={() => toast("Invoice download (mock)")}
                  className="text-muted-foreground hover:text-foreground"
                  aria-label="Download invoice"
                >
                  <Download className="size-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      </Panel>
    </div>
  );
}

interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  created: string;
  lastUsed: string;
  scopes: string[];
}

const initialKeys: ApiKey[] = [
  {
    id: "key_1",
    name: "Production server",
    prefix: "oo_live_9f2c",
    created: "Oct 12, 2026",
    lastUsed: "2 minutes ago",
    scopes: ["agents:read", "conversations:write", "tools:invoke"],
  },
  {
    id: "key_2",
    name: "Staging",
    prefix: "oo_test_4a81",
    created: "Sep 28, 2026",
    lastUsed: "Yesterday",
    scopes: ["agents:read", "agents:write"],
  },
];

function ApiKeysSettings() {
  const [keys, setKeys] = React.useState(initialKeys);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [revealed, setRevealed] = React.useState<{ name: string; secret: string } | null>(null);
  const [busyId, setBusyId] = React.useState<string | null>(null);

  React.useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const remote = await listAuthApiKeys();
        if (!cancelled) {
          setKeys(remote.filter((key) => !key.revokedAt).map(apiKeyFromApi));
        }
      } catch (error) {
        if (
          !cancelled &&
          error instanceof AuthApiError &&
          (error.status === 401 || error.status === 403)
        ) {
          setKeys([]);
        }
        // Otherwise keep the demo keys when the API is unreachable.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleRevoke(key: ApiKey) {
    if (busyId) return;
    setBusyId(key.id);
    try {
      await revokeApiKey(key.id);
      setKeys((current) => current.filter((item) => item.id !== key.id));
      toast.success(`${key.name} revoked`);
    } catch (error) {
      if (error instanceof AuthApiError) {
        toast.error(error.message);
      } else {
        setKeys((current) => current.filter((item) => item.id !== key.id));
        toast.success(`${key.name} revoked`);
      }
    } finally {
      setBusyId(null);
    }
  }

  async function handleCreate(input: { name: string; scope: string }) {
    const role =
      input.scope === "read" ? "viewer" : input.scope === "all" ? "admin" : "member";
    try {
      const created = await createAuthApiKey({ name: input.name, role });
      setKeys((current) => [apiKeyFromApi(created), ...current]);
      setRevealed({ name: created.name, secret: created.secret });
      toast.success("API key created", {
        description: "Copy it now — it is only shown once.",
      });
    } catch (error) {
      if (error instanceof AuthApiError) {
        toast.error(error.message);
        return false;
      }
      setKeys((current) => [
        {
          id: `key_${Date.now()}`,
          name: input.name,
          prefix: `oo_live_${Math.random().toString(16).slice(2, 6)}`,
          created: "Just now",
          lastUsed: "Never",
          scopes:
            input.scope === "all"
              ? ["agents:read", "agents:write", "conversations:write"]
              : input.scope === "read"
                ? ["agents:read", "conversations:read"]
                : input.scope === "calls"
                  ? ["calls:write", "conversations:write"]
                  : ["agents:write"],
        },
        ...current,
      ]);
      toast.success("API key created", { description: "Demo key created locally." });
    }
    setCreateOpen(false);
    return true;
  }

  return (
    <div className="space-y-4">
      {revealed ? (
        <div className="rounded-xl border border-success/25 bg-success-soft p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-[11px] font-medium text-success">
              Copy “{revealed.name}” now — it will not be shown again.
            </div>
            <div className="flex items-center gap-1">
              <Button
                variant="ghost"
                size="xs"
                onClick={() => {
                  if (navigator.clipboard) navigator.clipboard.writeText(revealed.secret);
                  toast.success("API key copied");
                }}
              >
                <Copy className="size-3" /> Copy key
              </Button>
              <Button variant="ghost" size="xs" onClick={() => setRevealed(null)}>
                Dismiss
              </Button>
            </div>
          </div>
          <div className="mt-2 break-all rounded-lg border border-border bg-surface px-2.5 py-2 font-mono text-[10px] text-foreground">
            {revealed.secret}
          </div>
        </div>
      ) : null}
      <Panel
        title="API keys"
        description="Authenticate server-side SDK calls and webhook management."
        footer={
          <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="size-3.5" /> Create key
          </Button>
        }
      >
        <div className="space-y-2">
          {keys.map((key) => (
            <div key={key.id} className="rounded-lg border border-border px-3 py-3">
              <div className="flex flex-wrap items-start gap-2">
                <span className="grid size-7 place-items-center rounded-md bg-surface-strong text-muted-foreground">
                  <KeyRound className="size-3.5" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[11px] font-medium">{key.name}</span>
                    <Badge variant="success">Active</Badge>
                  </div>
                  <div className="mt-0.5 font-mono text-[10px] text-muted-foreground">
                    {key.prefix}••••••••••••
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {key.scopes.map((scope) => (
                      <span
                        key={scope}
                        className="rounded bg-surface-strong px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground"
                      >
                        {scope}
                      </span>
                    ))}
                  </div>
                  <div className="mt-1.5 text-[9px] text-subtle-foreground">
                    Created {key.created} · Last used {key.lastUsed}
                  </div>
                </div>
                <div className="flex items-center gap-1">
                  <Button
                    variant="ghost"
                    size="xs"
                    onClick={() => {
                      if (navigator.clipboard) navigator.clipboard.writeText(key.prefix);
                      toast.success("Key prefix copied");
                    }}
                  >
                    <Copy className="size-3" /> Copy
                  </Button>
                  <Button
                    variant="ghost"
                    size="xs"
                    className="text-danger"
                    disabled={busyId === key.id}
                    onClick={() => void handleRevoke(key)}
                  >
                    Revoke
                  </Button>
                </div>
              </div>
            </div>
          ))}
          {keys.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border-strong px-4 py-10 text-center text-[11px] text-muted-foreground">
              No API keys. Create one to use the server SDK.
            </div>
          ) : null}
        </div>
      </Panel>

      <div className="rounded-xl border border-border bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)] p-4">
        <div className="flex items-center gap-1.5 text-xs font-medium">
          <Lock className="size-3.5 text-[#6d3fc0]" /> Keys are shown once
        </div>
        <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
          Store keys in a secret manager. Requests are scoped, rate-limited, and logged in the
          audit trail. Rotate a key by creating a new one and revoking the old key.
        </p>
      </div>

      <CreateKeyDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreate={handleCreate}
      />
    </div>
  );
}

function CreateKeyDialog({
  open,
  onOpenChange,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (input: { name: string; scope: string }) => Promise<boolean>;
}) {
  const [name, setName] = React.useState("");
  const [scope, setScope] = React.useState("all");
  const [busy, setBusy] = React.useState(false);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create API key</DialogTitle>
          <DialogDescription>
            Scope the key to the smallest set of permissions it needs.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Key name">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="CI pipeline"
            />
          </Field>
          <Field label="Permissions">
            <Select value={scope} onValueChange={setScope}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">Full access</SelectItem>
                <SelectItem value="read">Read only</SelectItem>
                <SelectItem value="calls">Calls + conversations</SelectItem>
                <SelectItem value="config">Agent configuration</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] leading-relaxed text-muted-foreground">
            <ShieldCheck className="mt-0.5 size-3.5 shrink-0" />
            The key inherits the workspace's data residency and is invalidated if the member who
            created it is removed.
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!name.trim() || busy}
            onClick={() => {
              if (busy) return;
              setBusy(true);
              void onCreate({ name: name.trim(), scope })
                .then((ok) => {
                  if (ok) setName("");
                })
                .finally(() => setBusy(false));
            }}
          >
            {busy ? "Creating..." : "Create key"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function WebhooksSettings() {
  const [endpoints, setEndpoints] = React.useState<WebhookEndpoint[]>([]);
  const [events, setEvents] = React.useState<WebhookEventInfo[]>([]);
  const [stats, setStats] = React.useState<WebhookStats | null>(null);
  const [secret, setSecret] = React.useState("");
  const [loading, setLoading] = React.useState(true);
  const [addOpen, setAddOpen] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const [historyFor, setHistoryFor] = React.useState<WebhookEndpoint | null>(null);
  const [deliveries, setDeliveries] = React.useState<WebhookDelivery[]>([]);
  const [historyLoading, setHistoryLoading] = React.useState(false);

  const refresh = React.useCallback(async () => {
    const [nextEndpoints, nextStats] = await Promise.all([
      listWebhookEndpoints(),
      getWebhookStats(),
    ]);
    setEndpoints(nextEndpoints);
    setStats(nextStats);
  }, []);

  React.useEffect(() => {
    let active = true;
    Promise.all([
      listWebhookEndpoints(),
      getWebhookStats(),
      listWebhookEvents(),
      getWebhookSigningSecret(),
    ]).then(([nextEndpoints, nextStats, nextEvents, nextSecret]) => {
      if (!active) return;
      setEndpoints(nextEndpoints);
      setStats(nextStats);
      setEvents(nextEvents);
      setSecret(nextSecret ?? "");
      setLoading(false);
    });
    return () => {
      active = false;
    };
  }, []);

  async function handleTest(endpoint: WebhookEndpoint) {
    setBusyId(endpoint.id);
    const result = await testWebhookEndpoint(endpoint.id);
    setBusyId(null);
    if (!result) {
      toast.error("Could not test the endpoint", {
        description: "The API did not return a delivery result.",
      });
      return;
    }
    if (result.delivery.status === "success") {
      toast.success("Test event delivered", {
        description: `HTTP ${result.delivery.statusCode} · ${result.delivery.latencyMs} ms`,
      });
    } else {
      toast.error("Test event failed", {
        description: result.delivery.error || "No response from the endpoint.",
      });
    }
    await refresh();
  }

  async function handleToggle(endpoint: WebhookEndpoint) {
    setBusyId(endpoint.id);
    const next = await updateWebhookEndpoint(endpoint.id, {
      status: endpoint.status === "active" ? "paused" : "active",
    });
    setBusyId(null);
    if (!next) {
      toast.error("Could not update the endpoint");
      return;
    }
    await refresh();
    toast.success(next.status === "paused" ? "Endpoint paused" : "Endpoint resumed");
  }

  async function handleRemove(endpoint: WebhookEndpoint) {
    if (!window.confirm(`Remove ${endpoint.url}? Delivery history will be deleted.`)) {
      return;
    }
    setBusyId(endpoint.id);
    const deleted = await deleteWebhookEndpoint(endpoint.id);
    setBusyId(null);
    if (!deleted) {
      toast.error("Could not remove the endpoint");
      return;
    }
    await refresh();
    toast.success("Endpoint removed");
  }

  async function handleRotate() {
    setBusyId("secret");
    const rotated = await rotateWebhookSigningSecret();
    setBusyId(null);
    if (!rotated) {
      toast.error("Could not rotate the signing secret");
      return;
    }
    setSecret(rotated);
    toast.success("Signing secret rotated", {
      description: "Update every endpoint before the next delivery.",
    });
  }

  async function handleHistory(endpoint: WebhookEndpoint) {
    setHistoryFor(endpoint);
    setHistoryLoading(true);
    setDeliveries([]);
    const items = await listWebhookDeliveries(endpoint.id, 20);
    setDeliveries(items);
    setHistoryLoading(false);
  }

  async function handleCreate(input: { url: string; events: string[] }) {
    const created = await createWebhookEndpoint({ ...input, maxRetries: 2 });
    if (!created) {
      toast.error("Could not add the endpoint", {
        description: "Check the URL and selected event.",
      });
      return false;
    }
    setEndpoints((current) => [...current, created]);
    await refresh();
    toast.success("Endpoint added", {
      description: "Send a test event to verify delivery.",
    });
    return true;
  }

  return (
    <div className="space-y-4">
      <Panel
        title="Webhook endpoints"
        description="Receive signed events when conversations, tools, or contacts change."
        footer={
          <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
            <Plus className="size-3.5" /> Add endpoint
          </Button>
        }
      >
        {stats ? (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {[
              { label: "Endpoints", value: stats.endpoints },
              { label: "Deliveries · 7d", value: stats.deliveries7d },
              { label: "Success rate", value: `${stats.successRate}%` },
              { label: "Failing", value: stats.failing },
            ].map((item) => (
              <div
                key={item.label}
                className="rounded-lg border border-border bg-surface-subtle px-3 py-2"
              >
                <div className="text-[9px] uppercase tracking-[0.06em] text-subtle-foreground">
                  {item.label}
                </div>
                <div
                  className={cn(
                    "mt-0.5 text-sm font-semibold",
                    item.label === "Failing" && Number(item.value) > 0 && "text-danger"
                  )}
                >
                  {item.value}
                </div>
              </div>
            ))}
          </div>
        ) : null}

        {loading ? (
          <div className="py-6 text-center text-[11px] text-muted-foreground">
            Loading endpoints…
          </div>
        ) : null}

        <div className="space-y-2">
          {endpoints.map((endpoint) => (
            <div key={endpoint.id} className="rounded-lg border border-border px-3 py-3">
              <div className="flex flex-wrap items-start gap-2">
                <span
                  className={cn(
                    "mt-1 size-1.5 shrink-0 rounded-full",
                    endpoint.health === "healthy" ? "bg-success" : "bg-danger"
                  )}
                />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="break-all font-mono text-[10px] font-medium">{endpoint.url}</span>
                    <Badge variant={endpoint.health === "healthy" ? "success" : "danger"} dot>
                      {endpoint.health}
                    </Badge>
                    {endpoint.status === "paused" ? (
                      <Badge variant="neutral">paused</Badge>
                    ) : null}
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {endpoint.events.map((event) => (
                      <span
                        key={event}
                        className="rounded bg-surface-strong px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground"
                      >
                        {event}
                      </span>
                    ))}
                  </div>
                  <div className="mt-1.5 text-[9px] text-subtle-foreground">
                    {endpoint.deliveries7d} deliveries · {endpoint.successRate}% success · last 7
                    days
                    {endpoint.lastDeliveryAt ? ` · last ${endpoint.lastDeliveryAt}` : ""}
                  </div>
                  {endpoint.lastError ? (
                    <div className="mt-1 text-[9px] text-danger">{endpoint.lastError}</div>
                  ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  <Button
                    variant="ghost"
                    size="xs"
                    disabled={busyId === endpoint.id}
                    onClick={() => handleTest(endpoint)}
                  >
                    <ExternalLink className="size-3" />
                    {busyId === endpoint.id ? "Testing…" : "Test"}
                  </Button>
                  <Button variant="ghost" size="xs" onClick={() => handleHistory(endpoint)}>
                    <ArrowUpRight className="size-3" /> History
                  </Button>
                  <Button
                    variant="ghost"
                    size="xs"
                    disabled={busyId === endpoint.id}
                    onClick={() => handleToggle(endpoint)}
                  >
                    {endpoint.status === "active" ? "Pause" : "Resume"}
                  </Button>
                  <Button
                    variant="ghost"
                    size="xs"
                    className="text-danger"
                    disabled={busyId === endpoint.id}
                    onClick={() => handleRemove(endpoint)}
                  >
                    Remove
                  </Button>
                </div>
              </div>
            </div>
          ))}
        </div>
      </Panel>

      <Panel
        title="Signing secret"
        description="Verify every webhook with HMAC-SHA256 before trusting the payload."
      >
        <div className="flex flex-wrap items-center gap-2">
          <code className="min-w-0 flex-1 rounded-md border border-border bg-surface-subtle px-2.5 py-2 font-mono text-[10px] text-muted-foreground">
            {secret ? `${secret.slice(0, 10)}${"•".repeat(18)}` : "whsec_••••••••••••••••••••••••"}
          </code>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              if (!secret) {
                toast.error("Signing secret is not loaded yet");
                return;
              }
              if (navigator.clipboard) navigator.clipboard.writeText(secret);
              toast.success("Signing secret copied");
            }}
          >
            <Copy className="size-3.5" /> Copy
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={busyId === "secret"}
            onClick={handleRotate}
          >
            {busyId === "secret" ? "Rotating…" : "Rotate"}
          </Button>
        </div>
      </Panel>

      <AddWebhookDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        events={events}
        onCreate={handleCreate}
      />

      <Dialog
        open={historyFor !== null}
        onOpenChange={(open) => {
          if (!open) setHistoryFor(null);
        }}
      >
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle>Delivery history</DialogTitle>
            <DialogDescription className="break-all">
              {historyFor?.url ?? ""}
            </DialogDescription>
          </DialogHeader>
          <DialogBody>
            {historyLoading ? (
              <div className="py-6 text-center text-[11px] text-muted-foreground">
                Loading deliveries…
              </div>
            ) : deliveries.length === 0 ? (
              <div className="py-6 text-center text-[11px] text-muted-foreground">
                No deliveries yet. Send a test event to get started.
              </div>
            ) : (
              <div className="space-y-2">
                {deliveries.map((delivery) => (
                  <div
                    key={delivery.id}
                    className="flex flex-wrap items-center gap-2 rounded-lg border border-border px-3 py-2 text-[10px]"
                  >
                    <Badge
                      variant={delivery.status === "success" ? "success" : "danger"}
                      dot
                    >
                      {delivery.status}
                    </Badge>
                    <span className="font-mono">{delivery.event}</span>
                    <span className="text-subtle-foreground">
                      HTTP {delivery.statusCode ?? "—"} · {delivery.latencyMs} ms ·{" "}
                      {delivery.attempts} attempt{delivery.attempts === 1 ? "" : "s"}
                    </span>
                    <span className="ml-auto text-subtle-foreground">
                      {delivery.createdAt}
                    </span>
                    {delivery.error ? (
                      <span className="w-full text-danger">{delivery.error}</span>
                    ) : null}
                  </div>
                ))}
              </div>
            )}
          </DialogBody>
          <DialogFooter>
            <Button variant="secondary" size="sm" onClick={() => setHistoryFor(null)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function AddWebhookDialog({
  open,
  onOpenChange,
  events,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  events: WebhookEventInfo[];
  onCreate: (input: { url: string; events: string[] }) => Promise<boolean>;
}) {
  const [url, setUrl] = React.useState("");
  const [event, setEvent] = React.useState("conversation.ended");
  const [submitting, setSubmitting] = React.useState(false);

  React.useEffect(() => {
    if (events.length > 0 && !events.some((item) => item.id === event)) {
      setEvent(events[0].id);
    }
  }, [events, event]);

  const validUrl = url.startsWith("https://") || url.startsWith("http://");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add webhook endpoint</DialogTitle>
          <DialogDescription>
            We POST JSON events and retry failed deliveries with exponential backoff.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Endpoint URL">
            <Input
              value={url}
              onChange={(input) => setUrl(input.target.value)}
              placeholder="https://your-app.com/webhooks/oneone"
            />
          </Field>
          <Field label="Event">
            <Select value={event} onValueChange={setEvent}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {events.map((item) => (
                  <SelectItem key={item.id} value={item.id}>
                    {item.id}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!validUrl || submitting}
            onClick={async () => {
              setSubmitting(true);
              const created = await onCreate({ url, events: [event] });
              setSubmitting(false);
              if (created) {
                setUrl("");
                onOpenChange(false);
              }
            }}
          >
            {submitting ? "Adding…" : "Add endpoint"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function ComplianceSettings() {
  const [retention, setRetention] = React.useState("90");
  const [piiRedaction, setPiiRedaction] = React.useState(true);
  const [recordingConsent, setRecordingConsent] = React.useState(true);
  const [zeroRetention, setZeroRetention] = React.useState(false);

  return (
    <div className="space-y-4">
      <Panel
        title="Data retention"
        description="How long transcripts, recordings, and events are stored."
        footer={
          <Button variant="primary" size="sm" onClick={() => toast.success("Retention policy saved")}>
            Save policy
          </Button>
        }
      >
        <Field label="Transcript retention">
          <Select value={retention} onValueChange={setRetention}>
            <SelectTrigger className="max-w-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="7">7 days</SelectItem>
              <SelectItem value="30">30 days</SelectItem>
              <SelectItem value="90">90 days</SelectItem>
              <SelectItem value="365">1 year</SelectItem>
              <SelectItem value="forever">Keep forever</SelectItem>
            </SelectContent>
          </Select>
        </Field>
        <div className="space-y-3 border-t border-border pt-3">
          <SettingRow
            icon={Lock}
            title="PII redaction"
            detail="Mask emails, phone numbers, and card numbers before storage."
            checked={piiRedaction}
            onChange={setPiiRedaction}
          />
          <SettingRow
            icon={ShieldCheck}
            title="Recording consent announcement"
            detail="Play a disclosure at the start of every recorded call."
            checked={recordingConsent}
            onChange={setRecordingConsent}
          />
          <SettingRow
            icon={Database}
            title="Zero data retention"
            detail="Discard transcripts immediately after the conversation ends. Disables analysis."
            checked={zeroRetention}
            onChange={setZeroRetention}
          />
        </div>
      </Panel>

      <Panel
        title="Certifications"
        description="Evidence for your security review."
        footer={
          <Button variant="secondary" size="sm" onClick={() => toast("Compliance pack download (mock)")}>
            <Download className="size-3.5" /> Download pack
          </Button>
        }
      >
        <div className="grid gap-2 sm:grid-cols-3">
          {["SOC 2 Type II", "GDPR", "HIPAA ready"].map((item) => (
            <div key={item} className="flex items-center gap-2 rounded-lg border border-border px-3 py-2.5">
              <ShieldCheck className="size-3.5 text-success" />
              <div>
                <div className="text-[11px] font-medium">{item}</div>
                <div className="text-[9px] text-subtle-foreground">Current</div>
              </div>
            </div>
          ))}
        </div>
        <div className="flex items-center justify-between rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
          <div className="flex items-center gap-2 text-[11px]">
            <Bell className="size-3.5 text-muted-foreground" /> Audit log streaming
          </div>
          <Button variant="ghost" size="xs" onClick={() => toast("Audit log export queued")}>
            Export log <ArrowUpRight className="size-3" />
          </Button>
        </div>
      </Panel>
    </div>
  );
}

function LimitsSettings() {
  const [minutes, setMinutes] = React.useState(30000);
  const [budget, setBudget] = React.useState(750);
  const [pauseAtLimit, setPauseAtLimit] = React.useState(true);
  const [emailAlerts, setEmailAlerts] = React.useState(true);
  const [rateLimit, setRateLimit] = React.useState(120);

  return (
    <div className="space-y-4">
      <Panel
        title="Spend controls"
        description="Stop runaway usage before it becomes a surprise invoice."
        footer={
          <Button variant="primary" size="sm" onClick={() => toast.success("Limits updated")}>
            Save limits
          </Button>
        }
      >
        <div>
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-medium">Monthly voice minutes</span>
            <span className="font-mono text-muted-foreground">{minutes.toLocaleString()}</span>
          </div>
          <Slider
            value={[minutes]}
            min={1000}
            max={60000}
            step={1000}
            onValueChange={(value) => setMinutes(value[0])}
            className="mt-2.5"
          />
          <div className="mt-1 flex justify-between text-[9px] text-subtle-foreground">
            <span>1,000</span>
            <span>60,000</span>
          </div>
        </div>
        <div>
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-medium">Monthly spend cap</span>
            <span className="font-mono text-muted-foreground">${budget.toLocaleString()}</span>
          </div>
          <Slider
            value={[budget]}
            min={100}
            max={3000}
            step={50}
            onValueChange={(value) => setBudget(value[0])}
            className="mt-2.5"
          />
          <div className="mt-1 flex justify-between text-[9px] text-subtle-foreground">
            <span>$100</span>
            <span>$3,000</span>
          </div>
        </div>
        <div>
          <Field label="Concurrent calls per agent">
            <Input
              value={rateLimit}
              onChange={(event) => setRateLimit(Number(event.target.value.replace(/\D/g, "")) || 0)}
              inputMode="numeric"
              className="max-w-[120px]"
            />
          </Field>
        </div>
        <div className="space-y-3 border-t border-border pt-3">
          <SettingRow
            icon={Gauge}
            title="Pause agents at limit"
            detail="Gracefully stop new calls instead of incurring overage."
            checked={pauseAtLimit}
            onChange={setPauseAtLimit}
          />
          <SettingRow
            icon={Mail}
            title="Email alerts at 80%"
            detail="Notify workspace admins before the limit is reached."
            checked={emailAlerts}
            onChange={setEmailAlerts}
          />
        </div>
      </Panel>

      <Panel
        title="Rate limits"
        description="Applied per API key and per conversation."
        footer={
          <Button variant="secondary" size="sm" onClick={() => toast("Limit increase requested (mock)")}>
            Request increase
          </Button>
        }
      >
        <div className="divide-y divide-border text-[11px]">
          {[
            { label: "API requests", value: "600 / min" },
            { label: "Concurrent calls", value: "80 per workspace" },
            { label: "Tool invocations", value: "30 per conversation" },
            { label: "Knowledge ingestion", value: "2 GB / hour" },
          ].map((row) => (
            <div key={row.label} className="flex items-center justify-between py-2.5 first:pt-0 last:pb-0">
              <span className="text-muted-foreground">{row.label}</span>
              <span className="font-mono text-[10px]">{row.value}</span>
            </div>
          ))}
        </div>
      </Panel>
    </div>
  );
}

function SettingRow({
  icon: Icon,
  title,
  detail,
  checked,
  onChange,
}: {
  icon: typeof Lock;
  title: string;
  detail: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <div className="flex items-start gap-2.5">
      <span className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-md bg-surface-strong text-muted-foreground">
        <Icon className="size-3" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[11px] font-medium">{title}</div>
        <div className="text-[10px] leading-relaxed text-muted-foreground">{detail}</div>
      </div>
      <Switch checked={checked} onCheckedChange={onChange} />
    </div>
  );
}
