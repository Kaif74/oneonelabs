"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Copy,
  KeyRound,
  Loader2,
  Plus,
  Save,
  ShieldAlert,
  Trash2,
  Webhook,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { AgentStatusBadge } from "@/components/common/status-badge";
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
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { deleteAgent, updateAgent } from "@/lib/oneone-api";

const languages = ["English (US)", "English (UK)", "Spanish (ES)", "German (DE)"];

export function AgentSettingsView({ agent }: { agent: Agent }) {
  const router = useRouter();
  const [name, setName] = React.useState(agent.name);
  const [description, setDescription] = React.useState(agent.description);
  const [language, setLanguage] = React.useState(agent.language);
  const [tags, setTags] = React.useState<string[]>(agent.tags);
  const [tagDraft, setTagDraft] = React.useState("");
  const [saving, setSaving] = React.useState(false);
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [confirmName, setConfirmName] = React.useState("");
  const [deleting, setDeleting] = React.useState(false);

  const dirty =
    name !== agent.name ||
    description !== agent.description ||
    language !== agent.language ||
    tags.join("\u0000") !== agent.tags.join("\u0000");

  function addTag() {
    const value = tagDraft.trim();
    if (!value || tags.includes(value) || tags.length >= 12) return;
    setTags((current) => [...current, value]);
    setTagDraft("");
  }

  async function save() {
    if (!name.trim()) {
      toast.error("The agent needs a name.");
      return;
    }
    setSaving(true);
    try {
      await updateAgent(agent.id, {
        name: name.trim(),
        description: description.trim(),
        language,
        tags,
      });
      toast.success("Agent settings saved");
      router.refresh();
    } catch (cause) {
      toast.error("Could not save agent settings", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (confirmName.trim() !== agent.name) {
      toast.error("Type the agent name to confirm deletion.");
      return;
    }
    setDeleting(true);
    try {
      await deleteAgent(agent.id);
      toast.success(`${agent.name} deleted`);
      router.push("/agents");
      router.refresh();
    } catch (cause) {
      toast.error("Could not delete the agent", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
      setDeleting(false);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Agent settings"
        description="Identity, access, and lifecycle details for this agent."
        actions={
          <Button
            variant="primary"
            size="sm"
            onClick={() => void save()}
            disabled={!dirty || saving}
          >
            {saving ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
            Save changes
          </Button>
        }
      />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="space-y-5">
          <Card>
            <CardHeader>
              <div>
                <CardTitle>Identity</CardTitle>
                <CardDescription>Shown in the workspace, API, and call reports.</CardDescription>
              </div>
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="md"
                status={agent.status}
              />
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-2">
              <Field label="Name">
                <Input value={name} onChange={(event) => setName(event.target.value)} />
              </Field>
              <Field label="Language">
                <Select value={language} onValueChange={setLanguage}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {languages.map((option) => (
                      <SelectItem key={option} value={option}>
                        {option}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Description" className="sm:col-span-2">
                <Textarea
                  value={description}
                  onChange={(event) => setDescription(event.target.value)}
                  className="min-h-16"
                />
              </Field>
              <Field label="Tags" hint="Used for filtering" className="sm:col-span-2">
                <div className="flex flex-wrap items-center gap-1.5 rounded-lg border border-border bg-surface p-2">
                  {tags.map((tag) => (
                    <Badge key={tag} variant="outline" className="gap-1">
                      {tag}
                      <button
                        type="button"
                        onClick={() => setTags((current) => current.filter((item) => item !== tag))}
                        className="text-subtle-foreground hover:text-foreground"
                        aria-label={`Remove ${tag}`}
                      >
                        ×
                      </button>
                    </Badge>
                  ))}
                  <div className="flex items-center gap-1">
                    <Input
                      value={tagDraft}
                      onChange={(event) => setTagDraft(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") {
                          event.preventDefault();
                          addTag();
                        }
                      }}
                      placeholder="Add tag"
                      className="h-7 w-28 border-0 bg-transparent px-1 text-[10px] shadow-none focus-visible:ring-0"
                    />
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={addTag}
                      disabled={!tagDraft.trim() || tags.length >= 12}
                      aria-label="Add tag"
                    >
                      <Plus className="size-3" />
                    </Button>
                  </div>
                </div>
              </Field>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div>
                <CardTitle>Webhooks</CardTitle>
                <CardDescription>
                  Call events are delivered by the workspace webhook endpoints.
                </CardDescription>
              </div>
              <Webhook className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="flex flex-wrap items-center justify-between gap-3">
              <p className="max-w-md text-[11px] leading-relaxed text-muted-foreground">
                Endpoints, event subscriptions, signing secrets, and delivery history are managed
                at the workspace level. Changes apply to every agent in the workspace.
              </p>
              <Button variant="secondary" size="sm" asChild>
                <Link href="/settings">Manage webhooks</Link>
              </Button>
            </CardContent>
          </Card>

          <Card className="border-[#f0c9c4]">
            <CardHeader>
              <div>
                <CardTitle className="text-danger">Danger zone</CardTitle>
                <CardDescription>
                  Archive or permanently delete this agent and its configuration.
                </CardDescription>
              </div>
              <ShieldAlert className="size-4 text-danger" />
            </CardHeader>
            <CardContent className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <div className="text-[11px] font-medium">Delete agent</div>
                <div className="text-[10px] text-muted-foreground">
                  This removes the agent, its versions, and tool bindings.
                </div>
              </div>
              <Button variant="danger" size="sm" onClick={() => setConfirmOpen(true)}>
                <Trash2 className="size-3.5" /> Delete agent
              </Button>
            </CardContent>
          </Card>
        </div>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Agent details</CardTitle>
                <CardDescription>Read-only platform information.</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-2.5 text-[10px]">
              <div className="flex items-center justify-between gap-3">
                <span className="text-muted-foreground">Status</span>
                <AgentStatusBadge status={agent.status} />
              </div>
              {[
                ["Agent ID", agent.id],
                ["Voice", `${agent.voiceName} (${agent.voiceId})`],
                ["Model", `${agent.llmProvider} · ${agent.llmModel}`],
                ["Language", agent.language],
                ["Temperature", agent.temperature.toFixed(2)],
                ["Updated", agent.updatedAt],
              ].map(([label, value]) => (
                <div key={label} className="flex items-center justify-between gap-3">
                  <span className="text-muted-foreground">{label}</span>
                  <span className="max-w-[190px] truncate font-mono text-foreground" title={value}>
                    {value}
                  </span>
                </div>
              ))}
              <Button
                variant="secondary"
                size="sm"
                className="mt-2 w-full"
                onClick={() => {
                  void navigator.clipboard
                    .writeText(agent.id)
                    .then(() => toast.success("Agent ID copied"))
                    .catch(() => toast.error("Could not copy the agent ID"));
                }}
              >
                <Copy className="size-3.5" /> Copy agent ID
              </Button>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>API access</CardTitle>
                <CardDescription>Call this agent from your backend.</CardDescription>
              </div>
              <KeyRound className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent>
              <p className="text-[11px] leading-relaxed text-muted-foreground">
                Start a conversation with the REST API or embed the web widget. API keys are
                managed at the workspace level.
              </p>
              <Button variant="secondary" size="sm" className="mt-3 w-full" asChild>
                <Link href="/settings">Manage API keys</Link>
              </Button>
            </CardContent>
          </Card>
        </div>
      </div>

      <Dialog open={confirmOpen} onOpenChange={setConfirmOpen}>
        <DialogContent size="sm">
          <DialogHeader>
            <DialogTitle>Delete {agent.name}?</DialogTitle>
            <DialogDescription>
              This removes the agent, its versions, and tool bindings. This action cannot be
              undone.
            </DialogDescription>
          </DialogHeader>
          <DialogBody>
            <Field label="Type the agent name to confirm">
              <Input
                value={confirmName}
                onChange={(event) => setConfirmName(event.target.value)}
                placeholder={agent.name}
              />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setConfirmOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              size="sm"
              onClick={() => void remove()}
              disabled={confirmName.trim() !== agent.name || deleting}
            >
              {deleting ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Delete agent
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
