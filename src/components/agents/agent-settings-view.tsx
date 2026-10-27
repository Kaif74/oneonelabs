"use client";

import * as React from "react";
import {
  Copy,
  Database,
  KeyRound,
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
import { Field, Input, Label, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

export function AgentSettingsView({ agent }: { agent: Agent }) {
  const [confirmOpen, setConfirmOpen] = React.useState(false);
  const [webhookEvents, setWebhookEvents] = React.useState(true);

  return (
    <PageShell>
      <PageHeader
        title="Agent settings"
        description="Identity, retention, and integration details for this agent."
        actions={
          <Button
            variant="primary"
            size="sm"
            onClick={() => toast.success("Agent settings saved")}
          >
            <Save className="size-3.5" /> Save changes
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
                <Input defaultValue={agent.name} />
              </Field>
              <Field label="Language">
                <Select defaultValue={agent.language}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="English (US)">English (US)</SelectItem>
                    <SelectItem value="English (UK)">English (UK)</SelectItem>
                    <SelectItem value="Spanish (ES)">Spanish (ES)</SelectItem>
                    <SelectItem value="German (DE)">German (DE)</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Description" className="sm:col-span-2">
                <Textarea defaultValue={agent.description} className="min-h-16" />
              </Field>
              <Field label="Tags" hint="Used for filtering" className="sm:col-span-2">
                <div className="flex flex-wrap gap-1.5 rounded-lg border border-border bg-surface p-2">
                  {agent.tags.map((tag) => (
                    <Badge key={tag} variant="outline" className="gap-1">
                      {tag}
                      <span className="text-subtle-foreground">×</span>
                    </Badge>
                  ))}
                  <button
                    type="button"
                    className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[10px] text-muted-foreground hover:text-foreground"
                  >
                    <Plus className="size-3" /> Add tag
                  </button>
                </div>
              </Field>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div>
                <CardTitle>Webhooks</CardTitle>
                <CardDescription>
                  Stream call events to your backend or an automation platform.
                </CardDescription>
              </div>
              <Webhook className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-3">
              <Field label="Endpoint URL">
                <Input defaultValue="https://api.innl.example/webhooks/agents" className="font-mono text-xs" />
              </Field>
              <Field label="Signing secret">
                <div className="flex gap-2">
                  <Input defaultValue="whsec_••••••••••••••••" className="font-mono text-xs" />
                  <Button variant="secondary" size="icon" aria-label="Copy secret">
                    <Copy className="size-3.5" />
                  </Button>
                </div>
              </Field>
              <div className="flex items-center justify-between border-t border-border pt-3">
                <div>
                  <div className="text-[11px] font-medium">Send conversation events</div>
                  <div className="text-[10px] text-muted-foreground">
                    conversation.started, transcript.updated, conversation.ended
                  </div>
                </div>
                <Switch checked={webhookEvents} onCheckedChange={setWebhookEvents} />
              </div>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => toast.success("Test event delivered (mock)")}
              >
                Send test event
              </Button>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div>
                <CardTitle>Data & retention</CardTitle>
                <CardDescription>Control what is stored after a call ends.</CardDescription>
              </div>
              <Database className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-3">
              <Field label="Retain transcripts">
                <Select defaultValue="90">
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="7">7 days</SelectItem>
                    <SelectItem value="30">30 days</SelectItem>
                    <SelectItem value="90">90 days</SelectItem>
                    <SelectItem value="365">1 year</SelectItem>
                    <SelectItem value="forever">Indefinitely</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Retain audio recordings">
                <Select defaultValue="30">
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="0">Do not store audio</SelectItem>
                    <SelectItem value="7">7 days</SelectItem>
                    <SelectItem value="30">30 days</SelectItem>
                    <SelectItem value="90">90 days</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <div className="flex items-center justify-between border-t border-border pt-3">
                <div>
                  <div className="text-[11px] font-medium">Redact PII before storage</div>
                  <div className="text-[10px] text-muted-foreground">
                    Emails, phone numbers, and card numbers are masked.
                  </div>
                </div>
                <Switch defaultChecked />
              </div>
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
                  Conversation history is retained under your data policy.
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
              {[
                ["Agent ID", agent.id],
                ["Workspace", "Inni's workspace"],
                ["Created", "Oct 12, 2026"],
                ["Version", "v12 · draft"],
                ["Runtime", "Pipecat 0.0.9x"],
                ["Region", "us-west-2"],
              ].map(([label, value]) => (
                <div key={label} className="flex items-center justify-between gap-3">
                  <span className="text-muted-foreground">{label}</span>
                  <span className="font-mono text-foreground">{value}</span>
                </div>
              ))}
              <Button
                variant="secondary"
                size="sm"
                className="mt-2 w-full"
                onClick={() => {
                  if (navigator.clipboard) navigator.clipboard.writeText(agent.id);
                  toast.success("Agent ID copied");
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
                <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
                  View API docs
                </a>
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
              <Input placeholder={agent.name} />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" size="sm" onClick={() => setConfirmOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              size="sm"
              onClick={() => {
                setConfirmOpen(false);
                toast("Delete is disabled in the prototype");
              }}
            >
              Delete agent
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
