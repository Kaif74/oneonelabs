"use client";

import * as React from "react";
import {
  AudioLines,
  Check,
  Cloud,
  Cpu,
  KeyRound,
  Pause,
  Play,
  Plus,
  Search,
  Settings2,
  Sparkles,
  UploadCloud,
} from "lucide-react";
import { toast } from "sonner";
import type { Voice } from "@/lib/types";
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
import { Field, Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { voices } from "@/lib/mock-data";
import { cn } from "@/lib/utils";

const providers = [
  {
    name: "Kokoro 82M",
    type: "Local TTS",
    latency: "~90 ms",
    languages: "8 languages",
    icon: Cpu,
    tone: "bg-[#fdf6e9] text-[#8a6114]",
  },
  {
    name: "Piper",
    type: "Local TTS",
    latency: "~45 ms",
    languages: "30+ languages",
    icon: Cpu,
    tone: "bg-[#eef7ef] text-[#237a43]",
  },
  {
    name: "XTTS v2",
    type: "Local TTS",
    latency: "~210 ms",
    languages: "17 languages",
    icon: AudioLines,
    tone: "bg-[#eef3ff] text-[#2d5bb8]",
  },
  {
    name: "Chatterbox",
    type: "Local TTS",
    latency: "~180 ms",
    languages: "23 languages",
    icon: Sparkles,
    tone: "bg-[#f4eeff] text-[#6d3fc0]",
  },
];

export function VoicesView() {
  const [query, setQuery] = React.useState("");
  const [tab, setTab] = React.useState("all");
  const [playingId, setPlayingId] = React.useState<string | null>(null);
  const [addOpen, setAddOpen] = React.useState(false);

  React.useEffect(() => {
    if (!playingId) return;
    const timeout = window.setTimeout(() => setPlayingId(null), 3200);
    return () => window.clearTimeout(timeout);
  }, [playingId]);

  const filtered = voices.filter((voice) => {
    const matchesTab =
      tab === "all" ||
      (tab === "multilingual" && !voice.locale.startsWith("en")) ||
      (tab === "english" && voice.locale.startsWith("en")) ||
      (tab === "cloned" && voice.cloned);
    const matchesQuery = `${voice.name} ${voice.provider} ${voice.language}`
      .toLowerCase()
      .includes(query.toLowerCase());
    return matchesTab && matchesQuery;
  });

  return (
    <PageShell>
      <PageHeader
        title="Voices"
        description="Production speech synthesis with open-source engines and optional bring-your-own provider keys."
        actions={
          <>
            <Button variant="secondary" size="sm" asChild>
              <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
                <Settings2 className="size-3.5" /> Provider settings
              </a>
            </Button>
            <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
              <Plus className="size-3.5" /> Add voice
            </Button>
          </>
        }
      />

      <div className="mb-5 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {providers.map((provider) => {
          const Icon = provider.icon;
          return (
            <div
              key={provider.name}
              className="flex items-start gap-3 rounded-xl border border-border bg-surface p-3.5"
            >
              <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg", provider.tone)}>
                <Icon className="size-4" />
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center justify-between gap-1">
                  <span className="truncate text-xs font-medium">{provider.name}</span>
                  <span className="flex items-center gap-1 text-[9px] text-success">
                    <span className="size-1.5 rounded-full bg-success" /> Ready
                  </span>
                </div>
                <div className="mt-0.5 text-[10px] text-muted-foreground">
                  {provider.type} · {provider.latency}
                </div>
                <div className="mt-0.5 text-[9px] text-subtle-foreground">
                  {provider.languages}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            <TabsTrigger value="all">All voices</TabsTrigger>
            <TabsTrigger value="english">English</TabsTrigger>
            <TabsTrigger value="multilingual">Multilingual</TabsTrigger>
            <TabsTrigger value="cloned">Cloned</TabsTrigger>
          </TabsList>
        </Tabs>
        <div className="relative ml-auto min-w-[200px] max-w-[280px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search voices..."
            className="h-8 pl-8 text-xs"
          />
        </div>
        <span className="text-[10px] text-subtle-foreground">{filtered.length} voices</span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
        {filtered.map((voice) => {
          const playing = playingId === voice.id;
          return (
            <Card key={voice.id} className="group overflow-hidden transition hover:border-border-strong">
              <div className="relative flex items-start gap-3 p-4">
                <AgentAvatar
                  initials={voice.name.slice(0, 2).toUpperCase()}
                  color={voice.color}
                  size="lg"
                />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <h3 className="truncate text-sm font-semibold tracking-[-0.01em]">
                      {voice.name}
                    </h3>
                    {voice.cloned ? <Badge variant="purple">Cloned</Badge> : null}
                  </div>
                  <div className="mt-0.5 text-[10px] text-muted-foreground">
                    {voice.provider}
                  </div>
                  <div className="mt-1 flex items-center gap-1.5">
                    <Badge variant="outline">{voice.locale}</Badge>
                    <span className="text-[9px] text-subtle-foreground">{voice.sampleRate}</span>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setPlayingId(playing ? null : voice.id)}
                  className={cn(
                    "grid size-8 shrink-0 place-items-center rounded-full border transition",
                    playing
                      ? "border-foreground bg-foreground text-white"
                      : "border-border bg-surface text-foreground hover:border-border-strong"
                  )}
                  aria-label={playing ? "Stop sample" : "Play sample"}
                >
                  {playing ? <Pause className="size-3.5" /> : <Play className="ml-0.5 size-3.5" />}
                </button>
              </div>
              <p className="line-clamp-2 min-h-8 px-4 text-[11px] leading-relaxed text-muted-foreground">
                {voice.description}
              </p>
              <div className="mt-3 flex h-8 items-center gap-[2px] px-4">
                {Array.from({ length: 42 }).map((_, index) => (
                  <span
                    key={index}
                    className={cn(
                      "w-full rounded-full transition-colors",
                      playing ? "animate-wave bg-foreground/55" : "bg-foreground/12"
                    )}
                    style={{
                      height: playing
                        ? `${20 + Math.abs(Math.sin(index * 0.65)) * 72}%`
                        : `${18 + Math.abs(Math.cos(index * 0.4)) * 30}%`,
                      animationDelay: `${(index % 8) * 85}ms`,
                    }}
                  />
                ))}
              </div>
              <div className="mt-3 flex flex-wrap gap-1 px-4">
                {voice.tags.map((tag) => (
                  <Badge key={tag} variant="outline">
                    {tag}
                  </Badge>
                ))}
              </div>
              <div className="mt-4 flex items-center justify-between border-t border-border px-4 py-2.5">
                <span className="text-[10px] text-subtle-foreground">
                  {voice.language}
                </span>
                <Button variant="ghost" size="xs">
                  Use voice
                </Button>
              </div>
            </Card>
          );
        })}
        {filtered.length === 0 ? (
          <div className="col-span-full rounded-xl border border-dashed border-border-strong px-6 py-14 text-center">
            <AudioLines className="mx-auto size-5 text-border-strong" />
            <p className="mt-2 text-xs font-medium">No voices found</p>
          </div>
        ) : null}
      </div>

      <div className="mt-6 grid gap-5 lg:grid-cols-[minmax(0,1fr)_360px]">
        <Card>
          <CardHeader>
            <div>
              <CardTitle>Provider keys</CardTitle>
              <CardDescription>
                Local engines work out of the box. Add keys only for hosted fallbacks.
              </CardDescription>
            </div>
            <Badge variant="success" dot>
              Local defaults active
            </Badge>
          </CardHeader>
          <CardContent className="divide-y divide-border">
            {[
              {
                name: "Kokoro / Piper / XTTS / Chatterbox",
                detail: "Self-hosted on this workspace's GPU worker",
                status: "Local",
                tone: "bg-[#eef7ef] text-[#237a43]",
                icon: Cpu,
              },
              {
                name: "ElevenLabs",
                detail: "Optional hosted TTS · bring your own key",
                status: "Not connected",
                tone: "bg-surface-strong text-muted-foreground",
                icon: Cloud,
              },
              {
                name: "OpenAI TTS",
                detail: "Optional hosted TTS · bring your own key",
                status: "Not connected",
                tone: "bg-surface-strong text-muted-foreground",
                icon: Cloud,
              },
              {
                name: "Cartesia Sonic",
                detail: "Optional low-latency hosted TTS",
                status: "Not connected",
                tone: "bg-surface-strong text-muted-foreground",
                icon: Cloud,
              },
            ].map((provider) => {
              const Icon = provider.icon;
              return (
                <div key={provider.name} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
                  <span className={cn("grid size-8 shrink-0 place-items-center rounded-lg", provider.tone)}>
                    <Icon className="size-4" />
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium">{provider.name}</div>
                    <div className="text-[10px] text-muted-foreground">{provider.detail}</div>
                  </div>
                  <Badge variant={provider.status === "Local" ? "success" : "outline"}>
                    {provider.status}
                  </Badge>
                  {provider.status !== "Local" ? (
                    <Button
                      variant="secondary"
                      size="xs"
                      onClick={() => toast("BYOK provider setup lands with the backend")}
                    >
                      <KeyRound className="size-3" /> Add key
                    </Button>
                  ) : (
                    <Check className="size-3.5 text-success" />
                  )}
                </div>
              );
            })}
          </CardContent>
        </Card>

        <div className="rounded-xl border border-border bg-[linear-gradient(145deg,#fcfbf7,#f4f1ff)] p-5">
          <span className="grid size-9 place-items-center rounded-lg bg-surface shadow-sm">
            <Sparkles className="size-4 text-[#6d4aff]" />
          </span>
          <h3 className="mt-3 text-sm font-semibold tracking-[-0.01em]">
            Clone or design a voice
          </h3>
          <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
            Upload a clean 30-second sample or start from a curated library. Cloning stays on
            your infrastructure by default.
          </p>
          <div className="mt-4 flex gap-2">
            <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
              Add a voice
            </Button>
            <Button variant="secondary" size="sm">
              Browse library
            </Button>
          </div>
        </div>
      </div>

      <AddVoiceDialog open={addOpen} onOpenChange={setAddOpen} />
    </PageShell>
  );
}

function AddVoiceDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add a voice</DialogTitle>
          <DialogDescription>
            Clone from a sample or create a synthetic voice with a local engine.
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          <Tabs defaultValue="clone">
            <TabsList className="w-full">
              <TabsTrigger value="clone" className="flex-1">
                Clone from sample
              </TabsTrigger>
              <TabsTrigger value="design" className="flex-1">
                Design a voice
              </TabsTrigger>
            </TabsList>
            <TabsContent value="clone" className="mt-4 space-y-3">
              <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-border-strong bg-surface-subtle/50 px-6 py-8 text-center">
                <span className="grid size-10 place-items-center rounded-full border border-border bg-surface">
                  <UploadCloud className="size-4 text-muted-foreground" />
                </span>
                <p className="mt-2 text-xs font-medium">Upload a voice sample</p>
                <p className="mt-1 text-[10px] text-subtle-foreground">
                  WAV or MP3 · 30 seconds to 5 minutes · clean audio
                </p>
                <Button variant="secondary" size="sm" className="mt-3">
                  Browse files
                </Button>
              </div>
              <Field label="Voice name">
                <Input placeholder="Front desk clone" />
              </Field>
            </TabsContent>
            <TabsContent value="design" className="mt-4 space-y-3">
              <Field label="Voice name">
                <Input placeholder="Aria - warm" />
              </Field>
              <Field label="Engine">
                <Select defaultValue="kokoro">
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="kokoro">Kokoro 82M · local</SelectItem>
                    <SelectItem value="piper">Piper · local</SelectItem>
                    <SelectItem value="xtts">XTTS v2 · local</SelectItem>
                    <SelectItem value="chatterbox">Chatterbox · local</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label="Language">
                <Select defaultValue="en-us">
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="en-us">English (US)</SelectItem>
                    <SelectItem value="en-gb">English (UK)</SelectItem>
                    <SelectItem value="es">Spanish</SelectItem>
                    <SelectItem value="de">German</SelectItem>
                    <SelectItem value="ja">Japanese</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
            </TabsContent>
          </Tabs>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            variant="primary"
            size="sm"
            onClick={() => {
              onOpenChange(false);
              toast.success("Voice queued for processing", {
                description: "Mock upload · local training lands in the voice module.",
              });
            }}
          >
            Create voice
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
