"use client";

import * as React from "react";
import {
  AudioLines,
  ChevronRight,
  CircleHelp,
  Info,
  Play,
  Save,
  Sparkles,
  Timer,
  Volume2,
} from "lucide-react";
import { toast } from "sonner";
import type { Agent } from "@/lib/types";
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
import { Switch } from "@/components/ui/switch";
import { voices } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const llmProviders: Record<string, string[]> = {
  "Local / vLLM": ["Qwen 3 32B", "Qwen 3 8B", "Llama 3.3 70B", "Mistral Small 3.2"],
  "Ollama (local)": ["Llama 3.1 8B", "Qwen 3 14B", "Gemma 3 12B"],
  "Groq (BYOK)": ["Llama 3.3 70B", "Llama 3.1 8B", "Qwen 3 32B"],
  "OpenAI (BYOK)": ["GPT-4.1", "GPT-4.1 mini", "GPT-4o"],
  "Anthropic (BYOK)": ["Claude Sonnet 4.5", "Claude Haiku 4.5"],
  "Together (BYOK)": ["Llama 3.3 70B Turbo", "Qwen 3 235B", "DeepSeek V3"],
};

export function AgentConfig({ agent }: { agent: Agent }) {
  const [name, setName] = React.useState(agent.name);
  const [description, setDescription] = React.useState(agent.description);
  const [firstMessage, setFirstMessage] = React.useState(agent.firstMessage);
  const [systemPrompt, setSystemPrompt] = React.useState(agent.systemPrompt);
  const [language, setLanguage] = React.useState(agent.language);
  const [provider, setProvider] = React.useState(agent.llmProvider);
  const [model, setModel] = React.useState(agent.llmModel);
  const [temperature, setTemperature] = React.useState([0.4]);
  const [maxTokens, setMaxTokens] = React.useState("1024");
  const [voiceId, setVoiceId] = React.useState(agent.voiceId);
  const [turnDetection, setTurnDetection] = React.useState("semantic");
  const [sensitivity, setSensitivity] = React.useState([62]);
  const [interruptions, setInterruptions] = React.useState(true);
  const [voicemail, setVoicemail] = React.useState(false);
  const [recording, setRecording] = React.useState(true);
  const [dirty, setDirty] = React.useState(false);
  const [playing, setPlaying] = React.useState(false);

  const voice = voices.find((item) => item.id === voiceId) ?? voices[0];

  function mark() {
    setDirty(true);
  }

  function save() {
    setDirty(false);
    toast.success("Agent configuration saved", {
      description: "Mock save complete. The FastAPI agents API lands next.",
    });
  }

  function reset() {
    setName(agent.name);
    setDescription(agent.description);
    setFirstMessage(agent.firstMessage);
    setSystemPrompt(agent.systemPrompt);
    setLanguage(agent.language);
    setProvider(agent.llmProvider);
    setModel(agent.llmModel);
    setTemperature([0.4]);
    setMaxTokens("1024");
    setVoiceId(agent.voiceId);
    setTurnDetection("semantic");
    setSensitivity([62]);
    setInterruptions(true);
    setVoicemail(false);
    setRecording(true);
    setDirty(false);
    toast("Changes discarded");
  }

  function previewVoice() {
    setPlaying(true);
    window.setTimeout(() => setPlaying(false), 3200);
  }

  function insertVariable(variable: string) {
    setSystemPrompt((current) => `${current}\n{{${variable}}}`);
    mark();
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
            <Button variant="ghost" size="sm" onClick={reset} disabled={!dirty}>
              Discard
            </Button>
            <Button variant="primary" size="sm" onClick={save}>
              <Save className="size-3.5" /> Save changes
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
              <Field label="Agent name">
                <Input
                  value={name}
                  onChange={(event) => {
                    setName(event.target.value);
                    mark();
                  }}
                />
              </Field>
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
              <Field
                label="Description"
                hint="Shown to your team"
                className="sm:col-span-2"
              >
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
                <span className="mr-1 text-[10px] uppercase tracking-wider text-subtle-foreground">
                  Insert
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
                <button
                  type="button"
                  onClick={() => toast("Prompt enhancer is a mock in this milestone")}
                  className="ml-auto flex items-center gap-1 text-[10px] font-medium text-[#6d4aff] hover:underline"
                >
                  <Sparkles className="size-3" /> Improve with AI
                </button>
              </div>
            </CardContent>
          </Card>

          <Card id="llm">
            <CardHeader>
              <div>
                <CardTitle>Language model</CardTitle>
                <CardDescription>
                  Open-source models run locally; provider keys are optional.
                </CardDescription>
              </div>
              <Badge variant="success" dot>
                Connected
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
              <Field label="Model">
                <Select
                  value={model}
                  onValueChange={(value) => {
                    setModel(value);
                    mark();
                  }}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {(llmProviders[provider] ?? [model]).map((item) => (
                      <SelectItem key={item} value={item}>
                        {item}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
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
              <Field label="Max response tokens" description="Longer limits can increase latency.">
                <Input
                  value={maxTokens}
                  onChange={(event) => {
                    setMaxTokens(event.target.value);
                    mark();
                  }}
                  inputMode="numeric"
                />
              </Field>
              <div className="flex items-start gap-2 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 sm:col-span-2">
                <Info className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  This agent currently runs on a shared local vLLM pool. Add a Groq, OpenAI, or
                  Together key in provider settings to route traffic through a hosted model.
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
              <Select
                value={voiceId}
                onValueChange={(value) => {
                  setVoiceId(value);
                  mark();
                }}
              >
                <SelectTrigger className="h-auto py-2">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <AgentAvatar
                      initials={voice.name.slice(0, 2).toUpperCase()}
                      color={voice.color}
                      size="sm"
                    />
                    <div className="min-w-0 text-left">
                      <div className="truncate text-xs font-medium">{voice.name}</div>
                      <div className="truncate text-[10px] text-muted-foreground">
                        {voice.provider} · {voice.language}
                      </div>
                    </div>
                  </div>
                </SelectTrigger>
                <SelectContent>
                  {voices.map((item) => (
                    <SelectItem key={item.id} value={item.id}>
                      {item.name} · {item.provider}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <div className="rounded-lg border border-border bg-surface-subtle p-2.5">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={previewVoice}
                    className="grid size-8 shrink-0 place-items-center rounded-full bg-foreground text-white transition hover:bg-[#2b2b29]"
                    aria-label="Preview voice"
                  >
                    {playing ? (
                      <span className="flex items-end gap-[2px]">
                        {[6, 12, 9, 14].map((height, index) => (
                          <span
                            key={index}
                            className="w-[2px] animate-wave rounded-full bg-white"
                            style={{
                              height,
                              animationDelay: `${index * 100}ms`,
                            }}
                          />
                        ))}
                      </span>
                    ) : (
                      <Play className="ml-0.5 size-3.5" />
                    )}
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="text-[10px] font-medium">
                      {playing ? "Playing sample..." : `Preview ${voice.name}`}
                    </div>
                    <div className="text-[9px] text-subtle-foreground">
                      {voice.provider} · {voice.sampleRate}
                    </div>
                  </div>
                  <Volume2 className="size-3.5 text-muted-foreground" />
                </div>
                <div className="mt-2 flex h-8 items-center gap-[3px]">
                  {Array.from({ length: 36 }).map((_, index) => (
                    <span
                      key={index}
                      className={cn(
                        "w-full rounded-full",
                        playing ? "animate-wave bg-foreground/60" : "bg-foreground/15"
                      )}
                      style={{
                        height: playing ? `${25 + Math.abs(Math.sin(index * 0.8)) * 70}%` : "18%",
                        animationDelay: `${(index % 7) * 90}ms`,
                      }}
                    />
                  ))}
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Sample rate">
                  <Select defaultValue={voice.sampleRate}>
                    <SelectTrigger className="h-8 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="24 kHz">24 kHz</SelectItem>
                      <SelectItem value="22.05 kHz">22.05 kHz</SelectItem>
                      <SelectItem value="16 kHz">16 kHz</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                <Field label="Output">
                  <Select defaultValue="PCM">
                    <SelectTrigger className="h-8 text-xs">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="PCM">PCM</SelectItem>
                      <SelectItem value="Opus">Opus</SelectItem>
                      <SelectItem value="MP3">MP3</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
              </div>
              <Button variant="secondary" size="sm" asChild className="w-full">
                <a href="/voices">
                  Browse voice library <ChevronRight className="size-3.5" />
                </a>
              </Button>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Turn detection</CardTitle>
                <CardDescription>When the agent stops listening and replies.</CardDescription>
              </div>
              <Timer className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-4">
              <Field label="Detection mode">
                <Select
                  value={turnDetection}
                  onValueChange={(value) => {
                    setTurnDetection(value);
                    mark();
                  }}
                >
                  <SelectTrigger className="h-8 text-xs">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="semantic">Semantic VAD</SelectItem>
                    <SelectItem value="silero">Silero VAD</SelectItem>
                    <SelectItem value="manual">Manual / push to talk</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field
                label="Sensitivity"
                hint={`${sensitivity[0]}%`}
                description="Higher values respond faster but may interrupt the caller."
              >
                <div className="pt-1.5">
                  <Slider
                    value={sensitivity}
                    min={0}
                    max={100}
                    step={1}
                    onValueChange={(value) => {
                      setSensitivity(value);
                      mark();
                    }}
                  />
                </div>
              </Field>
              <div className="flex items-center justify-between gap-3 border-t border-border pt-3">
                <div>
                  <div className="text-[11px] font-medium">Allow interruptions</div>
                  <div className="text-[10px] text-muted-foreground">
                    Let callers barge in while the agent speaks.
                  </div>
                </div>
                <Switch
                  checked={interruptions}
                  onCheckedChange={(value) => {
                    setInterruptions(value);
                    mark();
                  }}
                />
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Call behavior</CardTitle>
                <CardDescription>Limits and end-of-call handling.</CardDescription>
              </div>
              <CircleHelp className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <Field label="Max duration">
                  <Input defaultValue="15 min" className="h-8 text-xs" />
                </Field>
                <Field label="Idle timeout">
                  <Input defaultValue="20 sec" className="h-8 text-xs" />
                </Field>
              </div>
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-[11px] font-medium">Voicemail detection</div>
                  <div className="text-[10px] text-muted-foreground">
                    Leave a message when an answering machine answers.
                  </div>
                </div>
                <Switch
                  checked={voicemail}
                  onCheckedChange={(value) => {
                    setVoicemail(value);
                    mark();
                  }}
                />
              </div>
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-[11px] font-medium">Call recording</div>
                  <div className="text-[10px] text-muted-foreground">
                    Store audio for review and evaluations.
                  </div>
                </div>
                <Switch
                  checked={recording}
                  onCheckedChange={(value) => {
                    setRecording(value);
                    mark();
                  }}
                />
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    </PageShell>
  );
}
