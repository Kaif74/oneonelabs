"use client";

import * as React from "react";
import Link from "next/link";
import {
  ArrowLeft,
  BarChart3,
  CheckCheck,
  ChevronDown,
  Download,
  Flag,
  Pause,
  Play,
  Search,
  Star,
  Volume2,
} from "lucide-react";
import { toast } from "sonner";
import type { Conversation, TranscriptItem } from "@/lib/types";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { ChannelIcon } from "@/components/common/channel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { agents } from "@/lib/mock-data";
import { cn, formatCurrency, formatDuration } from "@/lib/utils";

const outcomeVariant: Record<
  string,
  "success" | "neutral" | "info" | "warning" | "danger" | "purple"
> = {
  Booked: "success",
  Resolved: "neutral",
  Info: "info",
  Escalated: "warning",
  Abandoned: "danger",
  "Demo booked": "purple",
  "Not qualified": "neutral",
};

const sentimentDot = {
  positive: "bg-success",
  neutral: "bg-muted-foreground",
  negative: "bg-danger",
};

const waveform = Array.from({ length: 64 }, (_, index) => {
  const value = Math.sin(index * 0.7) * 0.5 + Math.cos(index * 0.23) * 0.5;
  return Number((16 + Math.abs(value) * 68).toFixed(2));
});

function TranscriptLine({ item, agent }: { item: TranscriptItem; agent?: Conversation }) {
  if (item.role === "system") {
    return (
      <div className="my-2 flex items-center justify-center gap-2 text-[10px] text-subtle-foreground">
        <span className="h-px w-8 bg-border" />
        {item.text}
        <span className="h-px w-8 bg-border" />
      </div>
    );
  }

  if (item.role === "tool") {
    return (
      <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded bg-surface px-1.5 py-0.5 font-mono text-[10px] font-medium text-foreground">
            {item.toolName ?? "tool"}
          </span>
          <Badge variant={item.toolStatus === "success" ? "success" : "warning"} dot>
            {item.toolStatus === "success" ? "Success" : "Pending"}
          </Badge>
          {item.latencyMs ? (
            <span className="font-mono text-[9px] text-subtle-foreground">
              {item.latencyMs} ms
            </span>
          ) : null}
          <span className="ml-auto font-mono text-[9px] text-subtle-foreground">
            {item.time}
          </span>
        </div>
        <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[10px] leading-relaxed text-muted-foreground">
          {item.text}
        </pre>
      </div>
    );
  }

  const isAgent = item.role === "agent";
  const agentMeta = agents.find((entry) => entry.name === agent?.agentName);

  return (
    <div className={cn("flex items-start gap-2.5", !isAgent && "flex-row-reverse")}>
      {isAgent ? (
        <AgentAvatar
          initials={agentMeta?.initials ?? "AI"}
          color={agentMeta?.color ?? "stone"}
          size="sm"
        />
      ) : (
        <span className="grid size-7 shrink-0 place-items-center rounded-full bg-surface-strong text-[9px] font-semibold text-muted-foreground">
          {agent?.userName
            .split(" ")
            .map((part) => part[0])
            .join("") ?? "U"}
        </span>
      )}
      <div className={cn("max-w-[85%]", !isAgent && "text-right")}>
        <div
          className={cn(
            "rounded-xl px-3 py-2 text-xs leading-relaxed",
            isAgent
              ? "rounded-tl-sm border border-border bg-surface"
              : "rounded-tr-sm bg-foreground text-white"
          )}
        >
          {item.text}
        </div>
        <div
          className={cn(
            "mt-1 text-[9px] text-subtle-foreground",
            !isAgent && "text-right"
          )}
        >
          {isAgent ? agentMeta?.voiceName ?? "Agent" : agent?.userName.split(" ")[0] ?? "User"} ·{" "}
          {item.time}
        </div>
      </div>
    </div>
  );
}

export function ConversationsView({
  items,
  agentId,
}: {
  items: Conversation[];
  agentId?: string;
}) {
  const [selectedId, setSelectedId] = React.useState(items[0]?.id ?? "");
  const [query, setQuery] = React.useState("");
  const [channel, setChannel] = React.useState("all");
  const [outcome, setOutcome] = React.useState("all");
  const [tab, setTab] = React.useState("transcript");
  const [flagged, setFlagged] = React.useState(false);
  const [reviewed, setReviewed] = React.useState(false);
  const [playing, setPlaying] = React.useState(false);
  const [elapsed, setElapsed] = React.useState(0);

  const selected = items.find((item) => item.id === selectedId) ?? items[0];
  const filtered = items.filter((item) => {
    const matchesQuery =
      !query ||
      `${item.userName} ${item.summary} ${item.outcome} ${item.id}`
        .toLowerCase()
        .includes(query.toLowerCase());
    const matchesChannel = channel === "all" || item.channel === channel;
    const matchesOutcome = outcome === "all" || item.outcome === outcome;
    return matchesQuery && matchesChannel && matchesOutcome;
  });

  React.useEffect(() => {
    if (!playing || !selected) return;
    const interval = window.setInterval(() => {
      setElapsed((current) => {
        if (current >= selected.durationSec) {
          setPlaying(false);
          return 0;
        }
        return current + 1;
      });
    }, 1000);
    return () => window.clearInterval(interval);
  }, [playing, selected]);

  React.useEffect(() => {
    setPlaying(false);
    setElapsed(0);
    setFlagged(false);
    setReviewed(false);
    setTab("transcript");
  }, [selectedId]);

  return (
    <PageShell className="pb-6">
      <PageHeader
        title="Conversations"
        description={
          agentId
            ? "Review calls, transcripts, tool calls, and evaluation results."
            : "Every conversation across your workspace, in one place."
        }
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => toast.success("Export queued (CSV + audio links)")}
            >
              <Download className="size-3.5" /> Export
            </Button>
            {!agentId ? (
              <Button variant="secondary" size="sm" asChild>
                <Link href="/agents/hotel-reservation-agent/analysis">
                  <BarChart3 className="size-3.5" /> Analytics
                </Link>
              </Button>
            ) : null}
          </>
        }
      />

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1 sm:max-w-[320px]">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search by user, summary, or ID..."
            className="h-8 pl-8 text-xs"
          />
        </div>
        <Select value={channel} onValueChange={setChannel}>
          <SelectTrigger className="h-8 w-auto min-w-[120px] gap-2 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All channels</SelectItem>
            <SelectItem value="Web">Web</SelectItem>
            <SelectItem value="Phone">Phone</SelectItem>
            <SelectItem value="WhatsApp">WhatsApp</SelectItem>
            <SelectItem value="SMS">SMS</SelectItem>
            <SelectItem value="Slack">Slack</SelectItem>
          </SelectContent>
        </Select>
        <Select value={outcome} onValueChange={setOutcome}>
          <SelectTrigger className="h-8 w-auto min-w-[120px] gap-2 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All outcomes</SelectItem>
            <SelectItem value="Booked">Booked</SelectItem>
            <SelectItem value="Resolved">Resolved</SelectItem>
            <SelectItem value="Info">Info</SelectItem>
            <SelectItem value="Escalated">Escalated</SelectItem>
            <SelectItem value="Abandoned">Abandoned</SelectItem>
            <SelectItem value="Demo booked">Demo booked</SelectItem>
            <SelectItem value="Not qualified">Not qualified</SelectItem>
          </SelectContent>
        </Select>
        <div className="ml-auto hidden items-center gap-2 text-[10px] text-subtle-foreground sm:flex">
          {items.length} conversations
          <span className="text-border-strong">·</span>
          {formatCurrency(items.reduce((sum, item) => sum + item.cost, 0))} spent
        </div>
      </div>

      <Card className="overflow-hidden">
        <div className="grid lg:grid-cols-[350px_minmax(0,1fr)]">
          <div className="min-w-0 border-b border-border lg:border-b-0 lg:border-r">
            <div className="flex h-9 items-center justify-between border-b border-border px-3 text-[10px] font-medium uppercase tracking-wider text-subtle-foreground">
              <span>{filtered.length} results</span>
              <button
                type="button"
                className="flex items-center gap-1 normal-case tracking-normal text-muted-foreground hover:text-foreground"
              >
                Newest <ChevronDown className="size-3" />
              </button>
            </div>
            <div className="max-h-[320px] overflow-y-auto lg:max-h-[calc(100dvh-15.5rem)] lg:min-h-[520px]">
              {filtered.map((conversation) => {
                const active = conversation.id === selected?.id;
                return (
                  <button
                    key={conversation.id}
                    type="button"
                    onClick={() => setSelectedId(conversation.id)}
                    className={cn(
                      "flex w-full items-start gap-3 border-b border-border px-3 py-3 text-left transition last:border-0",
                      active ? "bg-surface-strong/70" : "hover:bg-surface-subtle/60"
                    )}
                  >
                    <span className="relative mt-0.5 grid size-8 shrink-0 place-items-center rounded-full bg-surface text-[10px] font-semibold text-muted-foreground ring-1 ring-border">
                      {conversation.userName
                        .split(" ")
                        .map((part) => part[0])
                        .join("")}
                      <span
                        className={cn(
                          "absolute -bottom-0.5 -right-0.5 size-2.5 rounded-full border-2 border-surface",
                          sentimentDot[conversation.sentiment]
                        )}
                      />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center justify-between gap-2">
                        <span className="truncate text-xs font-medium">
                          {conversation.userName}
                        </span>
                        <span className="shrink-0 text-[9px] text-subtle-foreground">
                          {conversation.startedAt.split(", ")[1] ?? conversation.startedAt}
                        </span>
                      </span>
                      <span className="mt-0.5 block truncate text-[10px] text-muted-foreground">
                        {conversation.summary}
                      </span>
                      <span className="mt-1.5 flex items-center gap-1.5">
                        <ChannelIcon channel={conversation.channel} className="size-5 rounded" />
                        <Badge
                          variant={outcomeVariant[conversation.outcome] ?? "neutral"}
                          className="h-4"
                        >
                          {conversation.outcome}
                        </Badge>
                        <span className="ml-auto font-mono text-[9px] text-subtle-foreground">
                          {formatDuration(conversation.durationSec)}
                        </span>
                      </span>
                    </span>
                  </button>
                );
              })}
              {filtered.length === 0 ? (
                <div className="px-4 py-12 text-center">
                  <p className="text-xs font-medium">No conversations found</p>
                  <p className="mt-1 text-[11px] text-muted-foreground">
                    Try a different search or filter.
                  </p>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="mt-3"
                    onClick={() => {
                      setQuery("");
                      setChannel("all");
                      setOutcome("all");
                    }}
                  >
                    Clear filters
                  </Button>
                </div>
              ) : null}
            </div>
          </div>

          {selected ? (
            <div className="flex min-h-[520px] flex-col">
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-4 py-3">
                <div className="flex min-w-0 items-center gap-2.5">
                  <span className="grid size-9 shrink-0 place-items-center rounded-full bg-surface-strong text-[11px] font-semibold text-muted-foreground">
                    {selected.userName
                      .split(" ")
                      .map((part) => part[0])
                      .join("")}
                  </span>
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <h2 className="truncate text-sm font-semibold">{selected.userName}</h2>
                      <Badge variant={outcomeVariant[selected.outcome] ?? "neutral"}>
                        {selected.outcome}
                      </Badge>
                      {reviewed ? <CheckCheck className="size-3.5 text-success" /> : null}
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-muted-foreground">
                      <span>{selected.userEmail}</span>
                      <span className="text-border-strong">·</span>
                      <span>{selected.channel}</span>
                      <span className="text-border-strong">·</span>
                      <span>{selected.startedAt}</span>
                      <span className="text-border-strong">·</span>
                      <span className="font-mono">{selected.id}</span>
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-1">
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={() => {
                      setFlagged((value) => !value);
                      toast(flagged ? "Flag removed" : "Conversation flagged for review");
                    }}
                    aria-label="Flag conversation"
                  >
                    <Flag className={flagged ? "size-3.5 fill-warning text-warning" : "size-3.5"} />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={() => {
                      setReviewed((value) => !value);
                      toast(reviewed ? "Marked as unreviewed" : "Marked as reviewed");
                    }}
                    aria-label="Mark reviewed"
                  >
                    <CheckCheck className={reviewed ? "size-3.5 text-success" : "size-3.5"} />
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() => toast.success("Transcript copied")}
                  >
                    <Download className="size-3.5" /> Export
                  </Button>
                </div>
              </div>

              <div className="border-b border-border px-4 py-2.5">
                <div className="flex items-center gap-3">
                  <Button
                    variant="primary"
                    size="icon-sm"
                    className="rounded-full"
                    onClick={() => setPlaying((value) => !value)}
                    aria-label={playing ? "Pause recording" : "Play recording"}
                  >
                    {playing ? <Pause className="size-3.5" /> : <Play className="ml-0.5 size-3.5" />}
                  </Button>
                  <div className="flex h-8 flex-1 items-center gap-[2px]">
                    {waveform.map((height, index) => {
                      const played = elapsed / selected.durationSec;
                      const passed = index / waveform.length <= played;
                      return (
                        <span
                          key={index}
                          className={cn(
                            "w-full rounded-full transition-colors",
                            playing && passed ? "bg-foreground/80" : passed ? "bg-foreground/70" : "bg-foreground/15",
                            playing && index / waveform.length <= played + 0.02 && "animate-wave"
                          )}
                          style={{
                            height: `${height}%`,
                            animationDelay: `${(index % 6) * 90}ms`,
                          }}
                        />
                      );
                    })}
                  </div>
                  <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                    {Math.floor(elapsed / 60)}:{(elapsed % 60).toString().padStart(2, "0")} /{" "}
                    {Math.floor(selected.durationSec / 60)}:
                    {(selected.durationSec % 60).toString().padStart(2, "0")}
                  </span>
                  <Volume2 className="hidden size-3.5 shrink-0 text-muted-foreground sm:block" />
                </div>
              </div>

              <div className="flex items-center justify-between border-b border-border px-4">
                <Tabs value={tab} onValueChange={setTab}>
                  <TabsList className="h-9 border-0 bg-transparent p-0">
                    {[
                      { value: "transcript", label: "Transcript" },
                      { value: "analysis", label: "Analysis" },
                      { value: "metadata", label: "Metadata" },
                    ].map((item) => (
                      <TabsTrigger
                        key={item.value}
                        value={item.value}
                        className="h-9 rounded-none border-b-2 border-transparent px-3 text-[11px] data-[state=active]:border-foreground data-[state=active]:bg-transparent data-[state=active]:shadow-none"
                      >
                        {item.label}
                      </TabsTrigger>
                    ))}
                  </TabsList>
                </Tabs>
                <span className="font-mono text-[9px] text-subtle-foreground">
                  Score {selected.score}/100
                </span>
              </div>

              <div className="flex-1 overflow-y-auto px-4 py-4 lg:max-h-[calc(100dvh-24rem)]">
                <Tabs value={tab} onValueChange={setTab}>
                  <TabsContent value="transcript" className="mt-0">
                    <div className="mb-4 rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
                      <div className="flex items-center gap-1.5 text-[10px] font-medium uppercase tracking-wider text-subtle-foreground">
                        <Star className="size-3" /> Summary
                      </div>
                      <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                        {selected.summary}
                      </p>
                      <div className="mt-2 flex flex-wrap gap-1">
                        {selected.tags.map((tag) => (
                          <Badge key={tag} variant="outline">
                            {tag}
                          </Badge>
                        ))}
                      </div>
                    </div>
                    <div className="space-y-4">
                      {selected.transcript.map((item) => (
                        <TranscriptLine key={item.id} item={item} agent={selected} />
                      ))}
                    </div>
                  </TabsContent>

                  <TabsContent value="analysis" className="mt-0 space-y-4">
                    <div className="grid gap-3 sm:grid-cols-3">
                      {[
                        { label: "Task completion", value: selected.evaluation.taskCompletion },
                        { label: "Tone", value: selected.evaluation.tone },
                        { label: "Accuracy", value: selected.evaluation.accuracy },
                      ].map((score) => (
                        <div
                          key={score.label}
                          className="rounded-lg border border-border bg-surface-subtle p-3"
                        >
                          <div className="text-[10px] text-muted-foreground">{score.label}</div>
                          <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">
                            {score.value}%
                          </div>
                          <div className="mt-2 h-1 overflow-hidden rounded-full bg-surface-strong">
                            <div
                              className="h-full rounded-full bg-foreground"
                              style={{ width: `${score.value}%` }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                    <div className="rounded-lg border border-border p-4">
                      <h3 className="text-xs font-semibold">Outcome</h3>
                      <div className="mt-2 flex flex-wrap gap-2">
                        <Badge variant={outcomeVariant[selected.outcome] ?? "neutral"}>
                          {selected.outcome}
                        </Badge>
                        <Badge variant={selected.sentiment === "positive" ? "success" : selected.sentiment === "negative" ? "danger" : "neutral"}>
                          {selected.sentiment} sentiment
                        </Badge>
                        <Badge variant="outline">score {selected.score}/100</Badge>
                      </div>
                      <p className="mt-3 text-[11px] leading-relaxed text-muted-foreground">
                        The agent achieved the caller&apos;s goal and confirmed the next step.
                        Evaluation is generated by the analysis module; scores are mocked in this
                        milestone.
                      </p>
                    </div>
                  </TabsContent>

                  <TabsContent value="metadata" className="mt-0">
                    <div className="divide-y divide-border rounded-lg border border-border">
                      {[
                        ["Conversation ID", selected.id],
                        ["Agent", selected.agentName],
                        ["Channel", selected.channel],
                        ["Started", selected.startedAt],
                        ["Duration", formatDuration(selected.durationSec)],
                        ["Cost", formatCurrency(selected.cost)],
                        ["LLM cost", formatCurrency(selected.llmCost)],
                        ["Sentiment", selected.sentiment],
                        ["Evaluation", `${selected.score}/100`],
                      ].map(([label, value]) => (
                        <div key={label} className="flex items-center justify-between gap-4 px-3 py-2">
                          <span className="text-[10px] text-muted-foreground">{label}</span>
                          <span className="font-mono text-[10px] text-foreground">{value}</span>
                        </div>
                      ))}
                    </div>
                  </TabsContent>
                </Tabs>
              </div>
            </div>
          ) : (
            <div className="grid min-h-[520px] place-items-center p-8 text-center">
              <div>
                <p className="text-sm font-medium">Select a conversation</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  Pick a call from the list to inspect the transcript.
                </p>
              </div>
            </div>
          )}
        </div>
      </Card>
    </PageShell>
  );
}
