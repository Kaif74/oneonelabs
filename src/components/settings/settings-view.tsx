"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertTriangle,
  ArrowUpRight,
  Bell,
  Building2,
  Check,
  Code2,
  Copy,
  CreditCard,
  Database,
  Download,
  ExternalLink,
  Fingerprint,
  Gauge,
  Globe2,
  KeyRound,
  Loader2,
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
import { Field, Input, Label } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import {
  createWebhookEndpoint,
  deleteWebhookEndpoint,
  getWebhookSigningSecret,
  getWebhookStats,
  listAgentDirectory,
  listWebhookDeliveries,
  listWebhookEndpoints,
  listWebhookEvents,
  rotateWebhookSigningSecret,
  testWebhookEndpoint,
  updateWebhookEndpoint,
} from "@/lib/oneone-api";
import {
  AuthApiError,
  createApiKey as createAuthApiKey,
  getApiKeyCatalog,
  getWorkspaceSettings,
  inviteMember,
  listApiKeys as listAuthApiKeys,
  listMembers as listAuthMembers,
  removeMember,
  revokeApiKey,
  rotateApiKey,
  updateMemberRole,
  updateWorkspaceSettings,
  type AuthApiKey,
  type AuthApiKeyCatalog,
  type AuthApiKeyPreset,
  type AuthMember,
  type WorkspaceSettings,
} from "@/lib/oneone-auth";
import {
  exportWorkspaceData,
  getDataRetention,
  purgeWorkspaceData,
  updateDataRetention,
  type DataRetentionWithPurgeConfirmation,
} from "@/lib/oneone-data";
import type {
  DataPurgeResult,
  DataPurgeScope,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEventInfo,
  WebhookStats,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { listProviderConnections, type ProviderConnection } from "@/lib/provider-client";
import { ProviderSettings, type ProviderSettingsData } from "./provider-settings";

type SectionId =
  | "providers"
  | "general"
  | "members"
  | "billing"
  | "data"
  | "api-keys"
  | "webhooks"
  | "developer-api";

const sections: {
  id: SectionId;
  label: string;
  icon: typeof Building2;
  group: string;
}[] = [
  { id: "providers", label: "AI connections", icon: KeyRound, group: "Workspace" },
  { id: "general", label: "General", icon: Building2, group: "Workspace" },
  { id: "members", label: "Members", icon: Users, group: "Workspace" },
  { id: "billing", label: "Billing & usage", icon: CreditCard, group: "Workspace" },
  { id: "data", label: "Data & privacy", icon: Database, group: "Workspace" },
  { id: "api-keys", label: "API keys", icon: KeyRound, group: "Developers" },
  { id: "webhooks", label: "Webhooks", icon: Webhook, group: "Developers" },
  { id: "developer-api", label: "Developer API", icon: Code2, group: "Developers" },
];

export function SettingsView({ initialSection, canManageCredentials }: {
  initialSection?: string;
  canManageCredentials: boolean;
}) {
  const router = useRouter();
  // A different admin may have changed this session's workspace role.
  const refreshCredentialAccess = React.useCallback(() => router.refresh(), [router]);
  const [active, setActive] = React.useState<SectionId>(
    () => sections.find(({ id }) => id === initialSection)?.id ?? "general",
  );
  const [providerData, setProviderData] = React.useState<ProviderSettingsData | null>(null);
  const pendingProviderLoad = React.useRef<Promise<void> | null>(null);
  const [providerBusy, setProviderBusy] = React.useState(false);
  const providerActionPending = React.useRef(false);
  const reloadProviders = React.useCallback(() => {
    if (pendingProviderLoad.current) return pendingProviderLoad.current;
    const load = Promise.all([listProviderConnections(), listAgentDirectory()])
      .then(([connections, agents]) => setProviderData({ connections, agents }))
      .finally(() => { pendingProviderLoad.current = null; });
    pendingProviderLoad.current = load;
    return load;
  }, []);

  function updateProviderConnection(result: ProviderConnection) {
    setProviderData((current) => {
      if (!current) return current;
      const exists = current.connections.some(({ id }) => id === result.id);
      const connections = exists
        ? current.connections.map((connection) => connection.id === result.id ? result : connection)
        : [...current.connections, result];
      return { ...current, connections };
    });
  }

  async function runProviderAction(action: () => Promise<void>) {
    if (providerActionPending.current) return;
    providerActionPending.current = true;
    setProviderBusy(true);
    try {
      await action();
    } finally {
      providerActionPending.current = false;
      setProviderBusy(false);
    }
  }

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
          {active === "providers" ? (
            <ProviderSettings
              key={String(canManageCredentials)}
              data={providerData}
              canManageCredentials={canManageCredentials}
              onAccessDenied={refreshCredentialAccess}
              reload={reloadProviders}
              busy={providerBusy}
              runAction={runProviderAction}
              updateConnection={updateProviderConnection}
            />
          ) : null}
          {active === "general" ? <GeneralSettings /> : null}
          {active === "members" ? <MembersSettings /> : null}
          {active === "billing" ? <BillingSettings /> : null}
          {active === "data" ? <DataSettings /> : null}
          {active === "api-keys" ? (
            canManageCredentials ? <ApiKeysSettings onAccessDenied={refreshCredentialAccess} /> : (
              <Panel title="API keys" description="Scoped credentials for the Developer API.">
                <p className="text-xs text-muted-foreground">
                  Only workspace owners and admins can manage API keys.
                </p>
              </Panel>
            )
          ) : null}
          {active === "webhooks" ? <WebhooksSettings /> : null}
          {active === "developer-api" ? <DeveloperApiSettings /> : null}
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
  const [settings, setSettings] = React.useState<WorkspaceSettings | null>(null);
  const [name, setName] = React.useState("");
  const [nameError, setNameError] = React.useState<string | null>(null);
  const nameId = React.useId();
  const nameInput = React.useRef<HTMLInputElement>(null);
  const [timezone, setTimezone] = React.useState("UTC");
  const [region, setRegion] = React.useState("us");
  const [retentionDays, setRetentionDays] = React.useState("90");
  const [billingEmail, setBillingEmail] = React.useState("");
  const [logoUrl, setLogoUrl] = React.useState("");
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);

  const apply = React.useCallback((next: WorkspaceSettings) => {
    setSettings(next);
    setName(next.name);
    setNameError(null);
    setTimezone(next.timezone || "UTC");
    setRegion(next.region || "us");
    setRetentionDays(String(next.retentionDays));
    setBillingEmail(next.billingEmail);
    setLogoUrl(next.logoUrl);
  }, []);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      apply(await getWorkspaceSettings());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load workspace settings.");
    } finally {
      setLoading(false);
    }
  }, [apply]);

  React.useEffect(() => {
    void load();
  }, [load]);

  async function save() {
    if (!name.trim()) {
      setNameError("The workspace needs a name.");
      nameInput.current?.focus();
      return;
    }
    const parsedRetention = Number(retentionDays);
    if (!Number.isFinite(parsedRetention) || parsedRetention < 1) {
      toast.error("Retention must be at least one day.");
      return;
    }
    setSaving(true);
    try {
      const next = await updateWorkspaceSettings({
        name: name.trim(),
        timezone,
        region,
        retentionDays: Math.round(parsedRetention),
        billingEmail: billingEmail.trim(),
        logoUrl: logoUrl.trim(),
      });
      apply(next);
      toast.success("Workspace updated");
    } catch (cause) {
      toast.error("Could not save workspace settings", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> Loading workspace settings...
      </div>
    );
  }

  if (error || !settings) {
    return (
      <div className="flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
        <span className="flex items-center gap-2">
          <AlertTriangle className="size-3.5" /> {error ?? "Workspace settings unavailable."}
        </span>
        <Button variant="secondary" size="xs" onClick={() => void load()}>
          Retry
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <Panel
        title="Workspace profile"
        description="Shown to teammates, in billing, and on shared conversation links."
        footer={
          <Button
            variant="primary"
            size="sm"
            onClick={() => void save()}
            disabled={saving}
          >
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Save changes
          </Button>
        }
      >
        <div className="flex items-center gap-4">
          <span className="grid size-14 place-items-center overflow-hidden rounded-xl bg-[linear-gradient(145deg,#f4eeff,#e5d9ff)] text-lg font-semibold text-[#6d3fc0]">
            {logoUrl ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={logoUrl} alt="" className="size-full object-cover" />
            ) : (
              name.slice(0, 2).toUpperCase() || "OO"
            )}
          </span>
          <div className="min-w-0 flex-1">
            <Field label="Logo URL" description="Public HTTPS URL to a PNG or SVG.">
              <Input
                value={logoUrl}
                onChange={(event) => setLogoUrl(event.target.value)}
                placeholder="https://cdn.example.com/logo.png"
              />
            </Field>
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label="Workspace name"
            htmlFor={nameId}
            error={nameError}
            renderControl={(controlProps) => (
              <Input
                {...controlProps}
                ref={nameInput}
                value={name}
                onChange={(event) => {
                  setName(event.target.value);
                  setNameError(null);
                }}
              />
            )}
          />
          <Field label="Workspace URL">
            <div className="flex items-center gap-1 rounded-lg border border-border bg-surface-subtle px-2.5">
              <span className="shrink-0 text-[11px] text-subtle-foreground">oneone.dev/</span>
              <span className="h-8 w-full truncate text-xs leading-8 text-muted-foreground">
                {settings.slug}
              </span>
            </div>
          </Field>
          <Field label="Default timezone">
            <Select value={timezone} onValueChange={setTimezone}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="UTC">UTC</SelectItem>
                <SelectItem value="America/New_York">America/New_York</SelectItem>
                <SelectItem value="America/Los_Angeles">America/Los_Angeles</SelectItem>
                <SelectItem value="Europe/London">Europe/London</SelectItem>
                <SelectItem value="Asia/Kolkata">Asia/Kolkata</SelectItem>
                <SelectItem value="Australia/Sydney">Australia/Sydney</SelectItem>
              </SelectContent>
            </Select>
          </Field>
          <Field label="Billing email">
            <Input
              type="email"
              value={billingEmail}
              onChange={(event) => setBillingEmail(event.target.value)}
              placeholder="billing@example.com"
            />
          </Field>
          <Field label="Conversation retention" description="Days before transcripts are purged.">
            <Input
              type="number"
              min={1}
              value={retentionDays}
              onChange={(event) => setRetentionDays(event.target.value)}
            />
          </Field>
        </div>
      </Panel>

      <Panel
        title="Data residency"
        description="Where conversation data and embeddings are stored at rest."
        footer={
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void save()}
            disabled={saving}
          >
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Save region
          </Button>
        }
      >
        <div className="grid gap-2 sm:grid-cols-2">
          {[
            { id: "us", label: "United States", detail: "us-east-1" },
            { id: "eu", label: "European Union", detail: "eu-west-1 · GDPR" },
          ].map((option) => {
            const active = region === option.id;
            return (
              <button
                key={option.id}
                type="button"
                onClick={() => setRegion(option.id)}
                className={cn(
                  "flex items-start gap-2.5 rounded-lg border p-3 text-left transition",
                  active
                    ? "border-foreground/30 bg-surface-subtle"
                    : "border-border hover:border-border-strong"
                )}
              >
                <Globe2 className="mt-0.5 size-4 text-muted-foreground" />
                <div className="flex-1">
                  <div className="flex items-center gap-2 text-[11px] font-medium">
                    {option.label}
                    {active ? <Check className="size-3 text-success" /> : null}
                  </div>
                  <div className="text-[10px] text-muted-foreground">{option.detail}</div>
                </div>
              </button>
            );
          })}
        </div>
        <p className="text-[10px] text-muted-foreground">
          Changing the region records the preference for new data. Moving existing data is
          performed by the platform operator during a maintenance window.
        </p>
      </Panel>
    </div>
  );
}

const purgeScopes: {
  value: DataPurgeScope;
  label: string;
  detail: string;
}[] = [
  {
    value: "conversations",
    label: "Conversations",
    detail:
      "Transcripts, runtime sessions, and linked tool calls. Calls and issues are kept and unlinked.",
  },
  {
    value: "end_users",
    label: "End users",
    detail: "End-user profiles. Conversations are kept and unlinked.",
  },
  {
    value: "campaigns",
    label: "Campaigns",
    detail: "Outbound campaigns and their imported contacts.",
  },
  {
    value: "knowledge",
    label: "Knowledge",
    detail: "Knowledge documents and their indexed chunks.",
  },
  {
    value: "all",
    label: "All customer data",
    detail:
      "All of the above plus calls, issues, analytics, tool calls, and webhook deliveries. Agents, tools, and settings are kept.",
  },
];

function DataSettings() {
  const [retention, setRetention] = React.useState<DataRetentionWithPurgeConfirmation | null>(null);
  const [retentionDays, setRetentionDays] = React.useState("90");
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [recordingEnabled, setRecordingEnabled] = React.useState(true);
  const [recordingMode, setRecordingMode] = React.useState("disclosure");
  const [recordingRetentionDays, setRecordingRetentionDays] = React.useState("90");
  const [recordingDisclosure, setRecordingDisclosure] = React.useState("");
  const [savingRecording, setSavingRecording] = React.useState(false);
  const [exporting, setExporting] = React.useState(false);
  const [purgeOpen, setPurgeOpen] = React.useState(false);
  const [lastPurge, setLastPurge] = React.useState<DataPurgeResult | null>(null);

  const apply = React.useCallback((next: DataRetentionWithPurgeConfirmation) => {
    setRetention(next);
    setRetentionDays(String(next.retentionDays));
    setRecordingEnabled(next.recordingEnabled);
    setRecordingMode(next.recordingConsentMode);
    setRecordingRetentionDays(String(next.recordingRetentionDays));
    setRecordingDisclosure(next.recordingDisclosureText);
  }, []);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      apply(await getDataRetention());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load data settings.");
    } finally {
      setLoading(false);
    }
  }, [apply]);

  React.useEffect(() => {
    void load();
  }, [load]);

  async function handleExport() {
    setExporting(true);
    try {
      const { blob, filename } = await exportWorkspaceData();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      toast.success("Export downloaded", { description: filename });
    } catch (cause) {
      toast.error("Could not export workspace data", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setExporting(false);
    }
  }

  async function saveRetention() {
    const parsed = Number(retentionDays);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 3650) {
      toast.error("Retention must be a whole number between 1 and 3650 days.");
      return;
    }
    setSaving(true);
    try {
      apply(await updateDataRetention(parsed));
      toast.success("Retention updated");
    } catch (cause) {
      toast.error("Could not update retention", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function saveRecording() {
    const parsed = Number(recordingRetentionDays);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 3650) {
      toast.error("Recording retention must be a whole number between 1 and 3650 days.");
      return;
    }
    setSavingRecording(true);
    try {
      apply(
        await updateDataRetention({
          recordingEnabled,
          recordingConsentMode: recordingMode,
          recordingRetentionDays: parsed,
          recordingDisclosureText: recordingDisclosure,
        })
      );
      toast.success("Recording settings updated");
    } catch (cause) {
      toast.error("Could not update recording settings", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSavingRecording(false);
    }
  }

  async function handlePurge(input: {
    workspaceId: string;
    confirmation: string;
    scope: DataPurgeScope;
  }): Promise<DataPurgeResult | null> {
    try {
      const result = await purgeWorkspaceData(input);
      setLastPurge(result);
      toast.success("Workspace data purged", {
        description: `${result.deletedTotal} row${result.deletedTotal === 1 ? "" : "s"} deleted.`,
      });
      return result;
    } catch (cause) {
      toast.error("Could not purge workspace data", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
      return null;
    }
  }

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> Loading data settings...
      </div>
    );
  }

  if (error || !retention) {
    return (
      <div className="flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
        <span className="flex items-center gap-2">
          <AlertTriangle className="size-3.5" /> {error ?? "Data settings unavailable."}
        </span>
        <Button variant="secondary" size="xs" onClick={() => void load()}>
          Retry
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <Panel
        title="Export workspace data"
        description="Download a JSON archive of this workspace for backup, migration, or a data request."
        footer={
          <Button
            variant="primary"
            size="sm"
            onClick={() => void handleExport()}
            disabled={exporting}
          >
            {exporting ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <Download className="size-3.5" />
            )}
            Export JSON
          </Button>
        }
      >
        <div className="grid gap-2 sm:grid-cols-3">
          {[
            { label: "Workspace", value: retention.workspaceName },
            { label: "Schema version", value: "1.0" },
            { label: "Retention", value: `${retention.retentionDays} days` },
          ].map((item) => (
            <div
              key={item.label}
              className="rounded-lg border border-border bg-surface-subtle px-3 py-2"
            >
              <div className="text-[9px] uppercase tracking-[0.06em] text-subtle-foreground">
                {item.label}
              </div>
              <div className="mt-0.5 truncate text-[11px] font-medium">{item.value}</div>
            </div>
          ))}
        </div>
        <p className="text-[10px] leading-relaxed text-muted-foreground">
          The archive contains agents, conversations with transcripts, end users, campaigns,
          calls, knowledge metadata, channels, integrations, guardrails, procedures, workflow,
          tools, tests, versions, issues, phone numbers, and webhook endpoints. Credentials and
          signing secrets are removed.
        </p>
      </Panel>

      <Panel
        title="Retention"
        description="How long conversation data is kept before it is eligible for deletion."
        footer={
          <Button
            variant="primary"
            size="sm"
            onClick={() => void saveRetention()}
            disabled={saving}
          >
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Save retention
          </Button>
        }
      >
        <Field
          label="Conversation retention (days)"
          description="Whole number between 1 and 3650 days."
        >
          <Input
            type="number"
            min={1}
            max={3650}
            value={retentionDays}
            onChange={(event) => setRetentionDays(event.target.value)}
          />
        </Field>
        <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] leading-relaxed text-muted-foreground">
          <ShieldCheck className="mt-0.5 size-3.5 shrink-0" />
          <span>
            Stored in <code className="font-mono">{retention.storage}</code>. The retention job
            (<code className="font-mono">python -m app.retention</code>) deletes expired
            conversations; use purge below to delete existing data now.
          </span>
        </div>
      </Panel>

      <Panel
        title="Call recording"
        description="Recording is configured on by default. Capture starts only after the per-call disclosure/consent requirements are satisfied."
        footer={
          <Button
            variant="primary"
            size="sm"
            onClick={() => void saveRecording()}
            disabled={savingRecording}
          >
            {savingRecording ? <Loader2 className="size-3.5 animate-spin" /> : null}
            Save recording settings
          </Button>
        }
      >
        <div className="flex items-center justify-between gap-3 rounded-lg border border-border px-3 py-2.5">
          <div>
            <div className="text-[11px] font-medium">Enable call recording</div>
            <div className="text-[10px] text-muted-foreground">
              Applies to new calls. Existing per-call policies are unchanged.
            </div>
          </div>
          <Switch checked={recordingEnabled} onCheckedChange={setRecordingEnabled} />
        </div>
        <Field
          label="Consent mode"
          description="none records without disclosure; disclosure announces before capture; explicit requires a disclosure and a consent decision; prior_consent requires verified campaign/contact consent."
        >
          <Select value={recordingMode} onValueChange={setRecordingMode}>
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">None</SelectItem>
              <SelectItem value="disclosure">Disclosure</SelectItem>
              <SelectItem value="explicit">Explicit consent</SelectItem>
              <SelectItem value="prior_consent">Prior consent</SelectItem>
            </SelectContent>
          </Select>
        </Field>
        <Field
          label="Recording retention (days)"
          description="Whole number between 1 and 3650 days before media is deleted."
        >
          <Input
            type="number"
            min={1}
            max={3650}
            value={recordingRetentionDays}
            onChange={(event) => setRecordingRetentionDays(event.target.value)}
          />
        </Field>
        <Field
          label="Disclosure text"
          description="Spoken when disclosure is required. Per-number consent messages override this."
        >
          <Input
            value={recordingDisclosure}
            maxLength={2000}
            onChange={(event) => setRecordingDisclosure(event.target.value)}
          />
        </Field>
      </Panel>

      <Panel
        title="Delete workspace data"
        description="Permanently remove customer data from this workspace. This cannot be undone."
        footer={
          <Button
            variant="danger"
            size="sm"
            disabled={!retention.purgeConfirmationPhrase}
            onClick={() => setPurgeOpen(true)}
          >
            <Trash2 className="size-3.5" /> Purge data
          </Button>
        }
      >
        <div className="flex items-start gap-3 rounded-lg border border-danger/25 bg-danger-soft px-3 py-3">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-danger" />
          <div className="text-[10px] leading-relaxed text-danger">
            Workspace members, users, API keys, agents, tools, and workspace settings are never
            deleted. Every purge requires the exact confirmation phrase shown in the dialog.
          </div>
        </div>
        {!retention.purgeConfirmationPhrase ? (
          <p className="text-xs text-muted-foreground">
            Purge confirmation is unavailable. Reload Settings after updating the backend.
          </p>
        ) : null}
        <div className="grid gap-2 sm:grid-cols-2">
          {purgeScopes.map((scope) => (
            <div key={scope.value} className="rounded-lg border border-border px-3 py-2.5">
              <div className="text-[11px] font-medium">{scope.label}</div>
              <div className="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">
                {scope.detail}
              </div>
            </div>
          ))}
        </div>
        {lastPurge ? (
          <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] text-muted-foreground">
            Last purge · {lastPurge.scope} · {lastPurge.deletedTotal} rows deleted
            {Object.keys(lastPurge.deleted).length > 0
              ? ` (${Object.entries(lastPurge.deleted)
                  .map(([table, count]) => `${table}: ${count}`)
                  .join(", ")})`
              : ""}
          </div>
        ) : null}
      </Panel>

      <PurgeDataDialog
        key={retention.workspaceId}
        open={purgeOpen}
        onOpenChange={setPurgeOpen}
        workspaceId={retention.workspaceId}
        workspaceName={retention.workspaceName}
        confirmationPhrase={retention.purgeConfirmationPhrase}
        onPurge={handlePurge}
      />
    </div>
  );
}

function PurgeDataDialog({
  open,
  onOpenChange,
  workspaceId,
  workspaceName,
  confirmationPhrase,
  onPurge,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId: string;
  workspaceName: string;
  confirmationPhrase: string | null;
  onPurge: (input: {
    workspaceId: string;
    confirmation: string;
    scope: DataPurgeScope;
  }) => Promise<DataPurgeResult | null>;
}) {
  const [scope, setScope] = React.useState<DataPurgeScope>("conversations");
  const [confirmation, setConfirmation] = React.useState("");
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (!open) {
      setScope("conversations");
      setConfirmation("");
    }
  }, [open]);

  const inputId = React.useId();
  const matches = confirmationPhrase !== null && confirmation === confirmationPhrase;

  return (
    <Dialog open={open} onOpenChange={(next) => (busy ? undefined : onOpenChange(next))}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Purge workspace data</DialogTitle>
          <DialogDescription>
            This permanently deletes the selected data from {workspaceName}. It cannot be
            undone.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Scope">
            <Select
              value={scope}
              disabled={busy}
              onValueChange={(value) => setScope(value as DataPurgeScope)}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {purgeScopes.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <p className="text-[10px] leading-relaxed text-muted-foreground">
            {purgeScopes.find((option) => option.value === scope)?.detail}
          </p>
          <div>
            <Label htmlFor={inputId}>Type the confirmation phrase</Label>
            <Input
              id={inputId}
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
              aria-describedby={inputId + "-instructions " + inputId + "-phrase"}
              placeholder={confirmationPhrase ?? ""}
              autoComplete="off"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              disabled={busy}
            />
            <p id={inputId + "-instructions"} className="mt-1.5 text-xs text-muted-foreground">
              Type the phrase exactly as shown, including capital letters.
            </p>
          </div>
          <code
            id={inputId + "-phrase"}
            className="block break-words rounded-lg border border-danger/25 bg-danger-soft px-3 py-2 text-xs text-danger"
          >
            {confirmationPhrase}
          </code>
        </DialogBody>
        <DialogFooter>
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => onOpenChange(false)}
          >
            Cancel
          </Button>
          <Button
            variant="danger"
            size="sm"
            disabled={!matches || busy}
            onClick={() => {
              if (busy || !matches) return;
              setBusy(true);
              void onPurge({ workspaceId, confirmation, scope })
                .then((result) => {
                  if (result) onOpenChange(false);
                })
                .finally(() => setBusy(false));
            }}
          >
            {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Trash2 className="size-3.5" />}
            Delete data
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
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

function expiryLabel(value: string | null): string {
  if (!value) return "No expiry";
  const iso = /(?:Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "No expiry";
  const days = Math.ceil((date.getTime() - Date.now()) / 86_400_000);
  if (days < 0) return "Expired";
  if (days === 0) return "Expires today";
  if (days === 1) return "Expires tomorrow";
  if (days <= 14) return `Expires in ${days} days`;
  return `Expires ${date.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}`;
}

function apiKeyFromApi(key: AuthApiKey): ApiKey {
  return {
    id: key.id,
    name: key.name,
    prefix: key.prefix,
    created: timeAgo(key.createdAt),
    lastUsed: timeAgo(key.lastUsedAt),
    expires: expiryLabel(key.expiresAt),
    keyType: key.keyType,
    role: key.role,
    scopes: key.scopes,
  };
}

function MembersSettings() {
  const [members, setMembers] = React.useState<Member[]>([]);
  const [query, setQuery] = React.useState("");
  const [inviteOpen, setInviteOpen] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      setMembers((await listAuthMembers()).map(memberFromApi));
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load members.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void load();
  }, [load]);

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
      toast.error(error instanceof Error ? error.message : "Could not change the role");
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
      toast.error(error instanceof Error ? error.message : "Could not remove the member");
    } finally {
      setBusyId(null);
    }
  }

  async function handleInvite(input: { email: string; role: Member["role"] }) {
    if (busyId) return false;
    setBusyId("invite");
    try {
      const result = await inviteMember({
        email: input.email,
        role: uiRoleToApi[input.role],
      });
      if (result.member) {
        setMembers((current) => [...current, memberFromApi(result.member!)]);
        toast.success("Member added");
      } else if (result.inviteUrl) {
        toast.success("Invite sent", {
          description: result.inviteUrl,
        });
        setMembers((current) => [
          ...current,
          {
            id: result.invitation?.id ?? `inv_${Date.now()}`,
            name: input.email.split("@")[0],
            email: input.email,
            initials: initialsFor(input.email),
            role: input.role,
            status: "invited",
            lastActive: "Invite sent just now",
          },
        ]);
      }
      setInviteOpen(false);
      return true;
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Could not send invite");
      return false;
    } finally {
      setBusyId(null);
    }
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
              {loading ? (
                <tr>
                  <td colSpan={5} className="px-3 py-8 text-center text-[11px] text-muted-foreground">
                    <Loader2 className="mx-auto mb-1 size-3.5 animate-spin" /> Loading members...
                  </td>
                </tr>
              ) : error ? (
                <tr>
                  <td colSpan={5} className="px-3 py-8 text-center text-[11px] text-danger">
                    <AlertTriangle className="mx-auto mb-1 size-3.5" /> {error}
                    <div className="mt-2">
                      <Button variant="secondary" size="xs" onClick={() => void load()}>
                        Retry
                      </Button>
                    </div>
                  </td>
                </tr>
              ) : filtered.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-3 py-8 text-center text-[11px] text-muted-foreground">
                    No members match that search.
                  </td>
                </tr>
              ) : null}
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
                        <DropdownMenuItem
                          onSelect={() => {
                            void navigator.clipboard
                              .writeText(member.email)
                              .then(() => toast.success("Email copied"))
                              .catch(() => toast.error("Could not copy the email"));
                          }}
                        >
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
      >
        <div className="flex items-start gap-3 rounded-lg border border-border px-3 py-3">
          <Fingerprint className="mt-0.5 size-4 text-muted-foreground" />
          <div>
            <div className="flex items-center gap-2 text-[11px] font-medium">
              SAML SSO <Badge variant="outline">Scale plan</Badge>
            </div>
            <p className="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">
              Works with Okta, Entra ID, and Google Workspace. Requires a verified domain.
              Contact your platform operator to enable SSO for this deployment.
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
  const [settings, setSettings] = React.useState<WorkspaceSettings | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      setSettings(await getWorkspaceSettings());
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load billing details.");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    void load();
  }, [load]);

  if (loading) {
    return (
      <div className="flex items-center gap-2 py-10 text-[11px] text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> Loading billing details...
      </div>
    );
  }

  if (error || !settings) {
    return (
      <div className="flex items-center justify-between gap-3 rounded-xl border border-danger/30 bg-danger-soft px-4 py-3 text-[11px] text-danger">
        <span className="flex items-center gap-2">
          <AlertTriangle className="size-3.5" /> {error ?? "Billing details unavailable."}
        </span>
        <Button variant="secondary" size="xs" onClick={() => void load()}>
          Retry
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <Card className="overflow-hidden bg-[linear-gradient(120deg,#fbfaf7,#f8f5ff)]">
        <CardContent className="flex flex-wrap items-start justify-between gap-4 p-5">
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-[15px] font-semibold tracking-[-0.02em]">
                {settings.plan || "Not set"}
              </h3>
              <Badge variant="purple">Current plan</Badge>
            </div>
            <div className="mt-1 text-[11px] text-muted-foreground">
              Billing is managed by your platform operator for this deployment.
            </div>
            <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-muted-foreground">
              {[
                `Region · ${settings.region || "us"}`,
                `Retention · ${settings.retentionDays} days`,
                `Billing email · ${settings.billingEmail || "not set"}`,
              ].map((item) => (
                <span key={item} className="flex items-center gap-1.5">
                  <Check className="size-3 text-success" /> {item}
                </span>
              ))}
            </div>
          </div>
        </CardContent>
      </Card>

      <Panel
        title="Plan changes and invoices"
        description="Usage metering and payment are handled outside this workspace."
      >
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          Contact your platform operator to change the plan, update the payment method, or
          download invoices. Workspace billing contact:{" "}
          <span className="font-medium text-foreground">
            {settings.billingEmail || "not configured"}
          </span>
          . You can update it from General settings.
        </p>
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
  expires: string;
  keyType: "role" | "scoped";
  role: string;
  scopes: string[];
}

const initialKeys: ApiKey[] = [];

function DeveloperApiSettings() {
  const [origin, setOrigin] = React.useState("");
  React.useEffect(() => {
    setOrigin(window.location.origin);
  }, []);
  return (
    <div className="space-y-4">
      <Panel
        title="Developer API"
        description="Build agents, workflows, tests, and webhook integrations with scoped keys."
      >
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          The Developer API is the supported subset of the OneOne HTTP API mounted under{" "}
          <code className="font-mono">/api/v1</code>. Authenticate with{" "}
          <code className="font-mono">Authorization: Bearer oneone_sk_…</code>. Every operation
          requires an explicit scope; anything not in the reference is refused for scoped keys.
        </p>
        <div className="grid gap-2 sm:grid-cols-3">
          <Link
            href="/developers"
            className="flex items-center justify-between rounded-lg border border-border px-3 py-2.5 text-[11px] font-medium transition hover:border-border-strong"
          >
            Developer API hub
            <ArrowUpRight className="size-3.5 text-muted-foreground" />
          </Link>
          <a
            href="/api/v1/openapi.json"
            target="_blank"
            rel="noreferrer"
            className="flex items-center justify-between rounded-lg border border-border px-3 py-2.5 font-mono text-[11px] transition hover:border-border-strong"
          >
            openapi.json
            <ExternalLink className="size-3.5 text-muted-foreground" />
          </a>
          <a
            href="/llms.txt"
            target="_blank"
            rel="noreferrer"
            className="flex items-center justify-between rounded-lg border border-border px-3 py-2.5 font-mono text-[11px] transition hover:border-border-strong"
          >
            llms.txt
            <ExternalLink className="size-3.5 text-muted-foreground" />
          </a>
        </div>
        {origin ? (
          <p className="text-[10px] text-subtle-foreground">
            Installation base URL: <code className="font-mono">{origin}</code>
          </p>
        ) : null}
      </Panel>

      <Panel
        title="Scope model"
        description="Scoped keys are default-deny. The Agent Builder preset covers drafting only."
      >
        <ul className="space-y-1.5 text-[11px] leading-relaxed text-muted-foreground">
          <li>• Agent Builder (default, 7 days): agent drafts, workflow read/replace, procedures, guardrails, tools, and binding existing provider connections.</li>
          <li>• Opt-in: publishing (<code className="font-mono">agents:publish</code>) and scripted test execution (<code className="font-mono">tests:run</code>).</li>
          <li>• Interactive-only, for every key: key management, workspace switching, account changes, team administration, licensing, and webhook signing secrets.</li>
          <li>• Provider credentials, live dialing, campaign dispatch, and destructive operations are never granted to scoped keys.</li>
        </ul>
      </Panel>
    </div>
  );
}

function ApiKeysSettings({ onAccessDenied }: { onAccessDenied: () => void }) {
  const refreshIfForbidden = React.useCallback((cause: unknown) => {
    if (cause instanceof AuthApiError && cause.status === 403) onAccessDenied();
  }, [onAccessDenied]);
  const [keys, setKeys] = React.useState<ApiKey[]>(initialKeys);
  const [catalog, setCatalog] = React.useState<AuthApiKeyCatalog | null>(null);
  const [createOpen, setCreateOpen] = React.useState(false);
  const [revealed, setRevealed] = React.useState<{ name: string; secret: string } | null>(null);
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    setLoading(true);
    try {
      const [remote, scopeCatalog] = await Promise.all([
        listAuthApiKeys(),
        getApiKeyCatalog(),
      ]);
      setKeys(remote.filter((key) => !key.revokedAt).map(apiKeyFromApi));
      setCatalog(scopeCatalog);
      setError(null);
    } catch (cause) {
      refreshIfForbidden(cause);
      setError(cause instanceof Error ? cause.message : "Could not load API keys.");
    } finally {
      setLoading(false);
    }
  }, [refreshIfForbidden]);

  React.useEffect(() => {
    void load();
  }, [load]);

  async function handleRevoke(key: ApiKey) {
    if (busyId) return;
    setBusyId(key.id);
    try {
      await revokeApiKey(key.id);
      setKeys((current) => current.filter((item) => item.id !== key.id));
      toast.success(`${key.name} revoked`);
    } catch (cause) {
      refreshIfForbidden(cause);
      toast.error("Could not revoke the key", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function handleRotate(key: ApiKey) {
    if (busyId) return;
    setBusyId(key.id);
    try {
      const replacement = await rotateApiKey(key.id);
      setKeys((current) => [apiKeyFromApi(replacement), ...current]);
      setRevealed({ name: replacement.name, secret: replacement.secret });
      toast.success("Replacement key created", {
        description: "Verify the new key, then revoke the old one.",
      });
    } catch (cause) {
      refreshIfForbidden(cause);
      toast.error("Could not rotate the key", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function handleCreate(input: {
    name: string;
    keyType: "role" | "scoped";
    role: string;
    preset?: string;
    scopes?: string[];
    expiresInDays?: number;
  }) {
    try {
      const created = await createAuthApiKey(input);
      setKeys((current) => [apiKeyFromApi(created), ...current]);
      setRevealed({ name: created.name, secret: created.secret });
      toast.success("API key created", {
        description: "Copy it now — it is only shown once.",
      });
      setCreateOpen(false);
      return true;
    } catch (cause) {
      refreshIfForbidden(cause);
      toast.error("Could not create the key", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
      return false;
    }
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
                  void navigator.clipboard
                    .writeText(revealed.secret)
                    .then(() => toast.success("API key copied"))
                    .catch(() => toast.error("Could not copy the API key"));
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
        description="Scoped credentials for the Developer API and server-side SDK calls."
        footer={
          <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="size-3.5" /> Create key
          </Button>
        }
      >
        <div className="space-y-2">
          {loading ? (
            <div className="flex items-center gap-2 py-6 text-[11px] text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" /> Loading API keys...
            </div>
          ) : error ? (
            <div className="flex items-center justify-between gap-3 rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[11px] text-danger">
              <span className="flex items-center gap-2">
                <AlertTriangle className="size-3.5" /> {error}
              </span>
              <Button variant="secondary" size="xs" onClick={() => void load()}>
                Retry
              </Button>
            </div>
          ) : keys.length === 0 ? (
            <p className="py-6 text-center text-[11px] text-muted-foreground">
              No API keys yet. Create one for server-side SDK access.
            </p>
          ) : null}
          {keys.map((key) => (
            <div key={key.id} className="rounded-lg border border-border px-3 py-3">
              <div className="flex flex-wrap items-start gap-2">
                <span className="grid size-7 place-items-center rounded-md bg-surface-strong text-muted-foreground">
                  <KeyRound className="size-3.5" />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[11px] font-medium">{key.name}</span>
                    {key.keyType === "scoped" ? (
                      <Badge variant="success">Scoped</Badge>
                    ) : (
                      <Badge variant="outline">Legacy role · {key.role}</Badge>
                    )}
                  </div>
                  <div className="mt-0.5 font-mono text-[10px] text-muted-foreground">
                    {key.prefix}••••••••••••
                  </div>
                  {key.keyType === "scoped" ? (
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
                  ) : (
                    <div className="mt-1.5 text-[9px] text-muted-foreground">
                      Role-based key. Prefer a scoped key for new integrations.
                    </div>
                  )}
                  <div className="mt-1.5 text-[9px] text-subtle-foreground">
                    Created {key.created} · Last used {key.lastUsed}
                    {key.keyType === "scoped" ? ` · ${key.expires}` : ""}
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
                    <Copy className="size-3" /> Copy prefix
                  </Button>
                  <Button
                    variant="ghost"
                    size="xs"
                    disabled={busyId === key.id}
                    onClick={() => void handleRotate(key)}
                  >
                    Rotate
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
          Store keys in a secret manager. Requests are scope-checked, rate-limited, and attributed
          to the key in the automation audit trail. Key management, workspace switching, account
          changes, team administration, and licensing always require an interactive session. Rotate
          a key by creating a replacement, verifying it, then revoking the original.
        </p>
      </div>

      <CreateKeyDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onCreate={handleCreate}
        catalog={catalog}
      />
    </div>
  );
}

function CreateKeyDialog({
  open,
  onOpenChange,
  onCreate,
  catalog,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreate: (input: {
    name: string;
    keyType: "role" | "scoped";
    role: string;
    preset?: string;
    scopes?: string[];
    expiresInDays?: number;
  }) => Promise<boolean>;
  catalog: AuthApiKeyCatalog | null;
}) {
  const [name, setName] = React.useState("");
  const [keyType, setKeyType] = React.useState<"role" | "scoped">("scoped");
  const [role, setRole] = React.useState("member");
  const [preset, setPreset] = React.useState("agent-builder");
  const [customScopes, setCustomScopes] = React.useState<string[]>([]);
  const [expiresInDays, setExpiresInDays] = React.useState("7");
  const [busy, setBusy] = React.useState(false);

  const presets: AuthApiKeyPreset[] = catalog?.presets ?? [];
  const selectedPreset = presets.find((item) => item.id === preset);
  const scopes = preset === "custom" ? customScopes : selectedPreset?.scopes ?? [];

  React.useEffect(() => {
    if (open) {
      setPreset(catalog?.defaultPreset ?? "agent-builder");
    }
  }, [open, catalog]);

  React.useEffect(() => {
    if (preset === "custom") return;
    const ttl = presets.find((item) => item.id === preset)?.ttlDays ?? 7;
    setExpiresInDays(String(ttl));
    // presets is derived from catalog; re-run when the preset changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preset, catalog]);

  const scopeGroups = Array.from(
    new Set((catalog?.scopes ?? []).map((scope) => scope.group))
  );
  const canSubmit = name.trim().length > 0 && (keyType === "role" || scopes.length > 0);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Create API key</DialogTitle>
          <DialogDescription>
            Scope the key to the smallest set of permissions it needs. Scoped keys expire;
            the Agent Builder preset lasts {presets.find((item) => item.id === "agent-builder")?.ttlDays ?? 7} days.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-3">
          <Field label="Key name">
            <Input
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Coding agent"
            />
          </Field>
          <Field label="Key type">
            <Select value={keyType} onValueChange={(value) => setKeyType(value as "role" | "scoped")}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="scoped">Scoped (recommended)</SelectItem>
                <SelectItem value="role">Legacy role-based</SelectItem>
              </SelectContent>
            </Select>
          </Field>

          {keyType === "scoped" ? (
            <>
              <Field label="Preset">
                <Select value={preset} onValueChange={setPreset}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {presets.map((item) => (
                      <SelectItem key={item.id} value={item.id}>
                        {item.name}
                      </SelectItem>
                    ))}
                    <SelectItem value="custom">Custom scopes</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              {preset !== "custom" && selectedPreset ? (
                <p className="text-[10px] leading-relaxed text-muted-foreground">
                  {selectedPreset.description}
                </p>
              ) : null}
              {preset === "custom" ? (
                <div className="max-h-64 space-y-3 overflow-y-auto rounded-lg border border-border p-3">
                  {scopeGroups.map((group) => (
                    <div key={group} className="space-y-1.5">
                      <div className="text-[9px] uppercase tracking-[0.06em] text-subtle-foreground">
                        {group}
                      </div>
                      {(catalog?.scopes ?? [])
                        .filter((scope) => scope.group === group)
                        .map((scope) => (
                          <label
                            key={scope.name}
                            className="flex cursor-pointer items-start gap-2 text-[10px]"
                          >
                            <input
                              type="checkbox"
                              className="mt-0.5"
                              checked={customScopes.includes(scope.name)}
                              onChange={(event) =>
                                setCustomScopes((current) =>
                                  event.target.checked
                                    ? [...current, scope.name]
                                    : current.filter((item) => item !== scope.name)
                                )
                              }
                            />
                            <span>
                              <span className="font-mono text-foreground">{scope.name}</span>
                              <span className="block text-muted-foreground">{scope.description}</span>
                            </span>
                          </label>
                        ))}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="flex flex-wrap gap-1">
                  {scopes.map((scope) => (
                    <span
                      key={scope}
                      className="rounded bg-surface-strong px-1.5 py-0.5 font-mono text-[9px] text-muted-foreground"
                    >
                      {scope}
                    </span>
                  ))}
                </div>
              )}
              <Field label="Lifetime (days)" description="Whole number between 1 and 3650 days.">
                <Input
                  type="number"
                  min={1}
                  max={3650}
                  value={expiresInDays}
                  onChange={(event) => setExpiresInDays(event.target.value)}
                />
              </Field>
            </>
          ) : (
            <Field label="Role">
              <Select value={role} onValueChange={setRole}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="admin">Admin · manage workspace</SelectItem>
                  <SelectItem value="member">Editor · build and publish</SelectItem>
                  <SelectItem value="viewer">Viewer · read only</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          )}

          <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] leading-relaxed text-muted-foreground">
            <ShieldCheck className="mt-0.5 size-3.5 shrink-0" />
            Key management, workspace switching, account changes, team administration, and
            licensing always require an interactive session. Publishing and scripted test
            execution are opt-in scopes, not part of the Agent Builder preset.
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!canSubmit || busy}
            onClick={() => {
              if (busy) return;
              setBusy(true);
              void onCreate({
                name: name.trim(),
                keyType,
                role,
                preset: keyType === "scoped" ? preset : undefined,
                scopes:
                  keyType === "scoped" && preset === "custom" ? customScopes : undefined,
                expiresInDays:
                  keyType === "scoped" ? Number(expiresInDays) || undefined : undefined,
              })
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
    ])
      .then(([nextEndpoints, nextStats, nextEvents, nextSecret]) => {
        if (!active) return;
        setEndpoints(nextEndpoints);
        setStats(nextStats);
        setEvents(nextEvents);
        setSecret(nextSecret ?? "");
      })
      .catch((cause) => {
        if (!active) return;
        toast.error("Could not load webhooks", {
          description: cause instanceof Error ? cause.message : "Check the API connection.",
        });
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  async function handleTest(endpoint: WebhookEndpoint) {
    setBusyId(endpoint.id);
    try {
      await testWebhookEndpoint(endpoint.id);
      toast.success("Test event queued", {
        description: "Open delivery history to check the result.",
      });
      await refresh();
    } catch (cause) {
      toast.error("Could not test the endpoint", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function handleToggle(endpoint: WebhookEndpoint) {
    setBusyId(endpoint.id);
    try {
      const next = await updateWebhookEndpoint(endpoint.id, {
        status: endpoint.status === "active" ? "paused" : "active",
      });
      await refresh();
      toast.success(next.status === "paused" ? "Endpoint paused" : "Endpoint resumed");
    } catch (cause) {
      toast.error("Could not update the endpoint", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function handleRemove(endpoint: WebhookEndpoint) {
    if (!window.confirm(`Remove ${endpoint.url}? Delivery history will be deleted.`)) {
      return;
    }
    setBusyId(endpoint.id);
    try {
      await deleteWebhookEndpoint(endpoint.id);
      await refresh();
      toast.success("Endpoint removed");
    } catch (cause) {
      toast.error("Could not remove the endpoint", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function handleRotate() {
    setBusyId("secret");
    try {
      const rotated = await rotateWebhookSigningSecret();
      if (!rotated) {
        throw new Error("The API did not return a signing secret.");
      }
      setSecret(rotated);
      toast.success("Signing secret rotated", {
        description: "Update every endpoint before the next delivery.",
      });
    } catch (cause) {
      toast.error("Could not rotate the signing secret", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setBusyId(null);
    }
  }

  async function handleHistory(endpoint: WebhookEndpoint) {
    setHistoryFor(endpoint);
    setHistoryLoading(true);
    setDeliveries([]);
    try {
      setDeliveries(await listWebhookDeliveries(endpoint.id, 20));
    } catch (cause) {
      toast.error("Could not load delivery history", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setHistoryLoading(false);
    }
  }

  async function handleCreate(input: { url: string; events: string[] }) {
    try {
      const created = await createWebhookEndpoint({ ...input, maxRetries: 2 });
      setEndpoints((current) => [...current, created]);
      await refresh();
      toast.success("Endpoint added", {
        description: "Send a test event to verify delivery.",
      });
      return true;
    } catch (cause) {
      toast.error("Could not add the endpoint", {
        description: cause instanceof Error ? cause.message : "Check the URL and selected event.",
      });
      return false;
    }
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
                      variant={delivery.status === "success" ? "success" : delivery.status === "failed" ? "danger" : "outline"}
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
