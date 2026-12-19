"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  AudioLines,
  ChevronRight,
  Info,
  Loader2,
  Save,
  Sparkles,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent, Voice } from "@/lib/types";
import { listVoices, updateAgent } from "@/lib/oneone-api";
import { getVoiceReadiness } from "@/lib/runtime-client";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, Input, Textarea } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";

const llmProviders: Record<string, string[]> = {
  "Local / vLLM": ["Qwen 3 32B", "Qwen 3 8B", "Llama 3.3 70B", "Mistral Small 3.2"],
  "Ollama (local)": ["Llama 3.1 8B", "Qwen 3 14B", "Gemma 3 12B"],
  "Groq (BYOK)": ["Llama 3.3 70B", "Llama 3.1 8B", "Qwen 3 32B"],
  "OpenAI (BYOK)": ["GPT-4.1", "GPT-4.1 mini", "GPT-4o"],
  "Anthropic (BYOK)": ["Claude Sonnet 4.5", "Claude Haiku 4.5"],
  "Together (BYOK)": ["Llama 3.3 70B Turbo", "Qwen 3 235B", "DeepSeek V3"],
};

export function AgentConfig({ agent }: { agent: Agent }) {
  const router = useRouter();
  const [name, setName] = React.useState(agent.name);
  const [nameError, setNameError] = React.useState<string | null>(null);
  const nameId = React.useId();
  const nameInput = React.useRef<HTMLInputElement>(null);
  const [description, setDescription] = React.useState(agent.description);
  const [firstMessage, setFirstMessage] = React.useState(agent.firstMessage);
  const [systemPrompt, setSystemPrompt] = React.useState(agent.systemPrompt);
  const [language, setLanguage] = React.useState(agent.language);
  const [provider, setProvider] = React.useState(agent.llmProvider);
  const [model, setModel] = React.useState(agent.llmModel);
  const [effectiveModel, setEffectiveModel] = React.useState<string | null>(null);
  const [modelSource, setModelSource] = React.useState<
    "connection" | "installation" | null
  >(null);
  const [temperature, setTemperature] = React.useState([agent.temperature]);
  const [voiceId, setVoiceId] = React.useState(agent.voiceId);
  const [voices, setVoices] = React.useState<Voice[]>([]);
  const [voicesLoading, setVoicesLoading] = React.useState(true);
  const [voicesError, setVoicesError] = React.useState<string | null>(null);
  const [dirty, setDirty] = React.useState(false);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    let cancelled = false;
    setVoicesLoading(true);
    listVoices()
      .then((items) => {
        if (!cancelled) {
          setVoices(items);
          setVoicesError(null);
        }
      })
      .catch((cause: unknown) => {
        if (!cancelled) {
          setVoicesError(
            cause instanceof Error ? cause.message : "Could not load the voice catalog."
          );
        }
      })
      .finally(() => {
        if (!cancelled) setVoicesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const voice = voices.find((item) => item.id === voiceId) ?? null;

  React.useEffect(() => {
    // The runtime uses the bound connection's model (or the installation
    // default), not the editable label, so show the model that actually runs.
    let cancelled = false;
    getVoiceReadiness(agent.id)
      .then((readiness) => {
        if (cancelled) return;
        setEffectiveModel(readiness.llm_model);
        setModelSource(
          readiness.llm_connection_id
            ? "connection"
            : readiness.llm_model
              ? "installation"
              : null
        );
      })
      .catch(() => {
        if (!cancelled) {
          setEffectiveModel(null);
          setModelSource(null);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [agent.id]);

  function mark() {
    setDirty(true);
  }

  function reset() {
    setName(agent.name);
    setNameError(null);
    setDescription(agent.description);
    setFirstMessage(agent.firstMessage);
    setSystemPrompt(agent.systemPrompt);
    setLanguage(agent.language);
    setProvider(agent.llmProvider);
    setModel(agent.llmModel);
    setTemperature([agent.temperature]);
    setVoiceId(agent.voiceId);
    setDirty(false);
    toast("Changes discarded");
  }

  function insertVariable(variable: string) {
    setSystemPrompt((current) => `${current}\n{{${variable}}}`);
    mark();
  }

  async function save() {
    if (!name.trim()) {
      setNameError("The agent needs a name.");
      nameInput.current?.focus();
      return;
    }
    setSaving(true);
    try {
      await updateAgent(agent.id, {
        name: name.trim(),
        description: description.trim(),
        firstMessage,
        systemPrompt,
        language,
        llmProvider: provider,
        llmModel: model,
        temperature: temperature[0],
        voiceId,
      });
      setDirty(false);
      toast.success("Agent configuration saved");
      router.refresh();
    } catch (cause) {
      toast.error("Could not save agent", {
        description: cause instanceof Error ? cause.message : "Check the API connection.",
      });
    } finally {
      setSaving(false);
    }
  }

  return (
    <PageShell>
      <PageHeader
        title="Agent"
        description="Configure how this agent introduces itself, reasons, and speaks."
        actions={
          <>
            {dirty ? (
              <span className="flex items-center gap-1.5 text-[11px] text-warning">
                <span className="size-1.5 rounded-full bg-warning" /> Unsaved changes
              </span>
            ) : (
              <span className="hidden items-center gap-1.5 text-[11px] text-muted-foreground sm:flex">
                <span className="size-1.5 rounded-full bg-success" /> All changes saved
              </span>
            )}
            <Button variant="ghost" size="sm" onClick={reset} disabled={!dirty || saving}>
              Discard
            </Button>
            <Button variant="primary" size="sm" onClick={() => void save()} disabled={saving}>
              {saving ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              Save changes
            </Button>
          </>
        }
      />

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="space-y-5">
          <Card>
            <CardHeader>
              <div>
                <CardTitle>Identity</CardTitle>
                <CardDescription>How this agent is labeled across the workspace.</CardDescription>
              </div>
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="md"
                status={agent.status}
              />
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-2">
              <Field
                label="Agent name"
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
                      mark();
                    }}
                  />
                )}
              />
              <Field label="Language">
                <Select
                  value={language}
                  onValueChange={(value) => {
                    setLanguage(value);
                    mark();
                  }}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="English (US)">English (US)</SelectItem>
                    <SelectItem value="English (UK)">English (UK)</SelectItem>
                    <SelectItem value="Spanish (ES)">Spanish (ES)</SelectItem>
                    <SelectItem value="German (DE)">German (DE)</SelectItem>
                    <SelectItem value="Japanese">Japanese</SelectItem>
                    <SelectItem value="Hindi">Hindi</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Description" hint="Shown to your team" className="sm:col-span-2">
                <Textarea
                  value={description}
                  onChange={(event) => {
                    setDescription(event.target.value);
                    mark();
                  }}
                  className="min-h-16"
                />
              </Field>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div>
                <CardTitle>Conversation</CardTitle>
                <CardDescription>
                  Set the opening line and the behavior that guides every turn.
                </CardDescription>
              </div>
              <Badge variant="outline">Prompt</Badge>
            </CardHeader>
            <CardContent className="space-y-4">
              <Field
                label="First message"
                hint={`${firstMessage.length} characters`}
                description="The agent speaks this immediately after the call connects."
              >
                <Textarea
                  value={firstMessage}
                  onChange={(event) => {
                    setFirstMessage(event.target.value);
                    mark();
                  }}
                  className="min-h-20"
                />
              </Field>
              <Field
                label="System prompt"
                hint={`${systemPrompt.length} characters`}
                description="Describe the agent's role, objectives, tone, and hard constraints. Dynamic variables resolve at call time."
              >
                <Textarea
                  value={systemPrompt}
                  onChange={(event) => {
                    setSystemPrompt(event.target.value);
                    mark();
                  }}
                  className="min-h-[300px] font-mono text-[11px] leading-[1.7]"
                />
              </Field>
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="mr-1 flex items-center gap-1 text-[10px] uppercase tracking-wider text-subtle-foreground">
                  <Sparkles className="size-3" /> Insert
                </span>
                {["current_date", "current_time", "guest_name", "reservation_id"].map(
                  (variable) => (
                    <button
                      key={variable}
                      type="button"
                      onClick={() => insertVariable(variable)}
                      className="rounded-md border border-border bg-surface-subtle px-1.5 py-1 font-mono text-[10px] text-muted-foreground transition hover:border-border-strong hover:text-foreground"
                    >
                      {`{{${variable}}}`}
                    </button>
                  )
                )}
              </div>
            </CardContent>
          </Card>

          <Card id="llm">
            <CardHeader>
              <div>
                <CardTitle>Language model</CardTitle>
                <CardDescription>
                  The provider and model the runtime calls for this agent.
                </CardDescription>
              </div>
              <Badge variant={model ? "success" : "warning"} dot>
                {model ? "Configured" : "Not configured"}
              </Badge>
            </CardHeader>
            <CardContent className="grid gap-4 sm:grid-cols-2">
              <Field label="Provider">
                <Select
                  value={provider}
                  onValueChange={(value) => {
                    setProvider(value);
                    setModel(llmProviders[value]?.[0] ?? model);
                    mark();
                  }}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.keys(llmProviders).map((item) => (
                      <SelectItem key={item} value={item}>
                        {item}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field
                label="Model"
                description={
                  modelSource === "connection"
                    ? "Set by the assigned LLM connection (Settings → AI connections)."
                    : modelSource === "installation"
                      ? "Using the installation default model."
                      : "Assign an LLM connection or configure the installation model."
                }
              >
                <Input
                  readOnly
                  aria-readonly="true"
                  value={effectiveModel ?? model}
                  className="bg-surface-subtle"
                />
              </Field>
              <Field
                label="Temperature"
                hint={temperature[0].toFixed(2)}
                description="Lower is more deterministic. 0.3-0.5 works well for voice."
              >
                <div className="pt-2">
                  <Slider
                    value={temperature}
                    min={0}
                    max={1}
                    step={0.05}
                    onValueChange={(value) => {
                      setTemperature(value);
                      mark();
                    }}
                  />
                </div>
              </Field>
              <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 sm:col-span-2">
                <Info className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  The runtime uses the workspace LLM endpoint. The provider and model here are
                  stored with the agent so you can switch models without changing server config.
                </p>
              </div>
            </CardContent>
          </Card>
        </div>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Voice</CardTitle>
                <CardDescription>Speech synthesis for this agent.</CardDescription>
              </div>
              <AudioLines className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-3">
              {voicesError ? (
                <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[10px] text-danger">
                  {voicesError}
                </div>
              ) : null}
              <Select
                value={voiceId || "connection-default"}
                onValueChange={(value) => {
                  setVoiceId(value === "connection-default" ? "" : value);
                  mark();
                }}
                disabled={voicesLoading}
              >
                <SelectTrigger className="h-auto py-2">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <AgentAvatar
                      initials={(voice?.name ?? (voiceId || "DG")).slice(0, 2).toUpperCase()}
                      color="stone"
                      size="sm"
                    />
                    <div className="min-w-0 text-left">
                      <div className="truncate text-xs font-medium">
                        {voice?.name ?? (voiceId || "Connection default")}
                      </div>
                      <div className="truncate text-[10px] text-muted-foreground">
                        {voice ? `${voice.provider} · ${voice.language}` : "Deepgram"}
                      </div>
                    </div>
                  </div>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="connection-default">Use connection’s TTS model</SelectItem>
                  {voices.map((item) => (
                    <SelectItem key={item.id} value={item.id}>
                      {item.name} · {item.provider}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <div className="rounded-lg border border-border bg-surface-subtle p-2.5">
                <div className="text-[10px] font-medium">
                  {voice ? voice.name : voiceId || "Connection default"}
                </div>
                <p className="mt-1 text-[10px] leading-relaxed text-muted-foreground">
                  {voice?.description || "The assigned speech connection supplies the default voice."}
                </p>
              </div>
              <Button variant="secondary" size="sm" asChild className="w-full">
                <a href="/voices">
                  Browse voice library <ChevronRight className="size-3.5" />
                </a>
              </Button>
            </CardContent>
          </Card>

          <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
            <CardContent className="p-4">
              <div className="flex items-center gap-2 text-xs font-medium">
                <Sparkles className="size-3.5 text-[#6d4aff]" /> Snapshot on save
              </div>
              <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">
                Every save records a version snapshot so you can restore this configuration
                later from the Versions tab.
              </p>
            </CardContent>
          </Card>
        </div>
      </div>
    </PageShell>
  );
}
