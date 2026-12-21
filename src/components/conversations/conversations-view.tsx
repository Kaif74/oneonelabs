"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  BarChart3,
  ChevronDown,
  Download,
  Search,
  Star,
} from "lucide-react";
import { toast } from "sonner";
import {
  getConversationTranscript,
  type ConversationInboxItem,
  type ConversationListFilters,
  type ConversationPage,
} from "@/lib/oneone-api";
import type { TranscriptItem } from "@/lib/types";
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

function TranscriptLine({ item, agent }: { item: TranscriptItem; agent?: ConversationInboxItem }) {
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
          {item.guardrailAction ? (
            <Badge
              variant={
                item.guardrailAction === "block"
                  ? "danger"
                  : item.guardrailAction === "redact"
                    ? "info"
                    : "warning"
              }
              dot
            >
              {item.guardrailAction === "block"
                ? "Blocked"
                : item.guardrailAction === "redact"
                  ? "Redacted"
                  : "Warning"}
            </Badge>
          ) : (
            <Badge
              variant={
                item.toolStatus === "success"
                  ? "success"
                  : item.toolStatus === "error"
                    ? "danger"
                    : "warning"
              }
              dot
            >
              {item.toolStatus === "success"
                ? "Success"
                : item.toolStatus === "error"
                  ? "Error"
                  : "Pending"}
            </Badge>
          )}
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
  const agentInitials = (agent?.agentName ?? "AI")
    .split(" ")
    .map((part) => part[0])
    .join("")
    .slice(0, 2);

  return (
    <div className={cn("flex items-start gap-2.5", !isAgent && "flex-row-reverse")}>
      {isAgent ? (
        <AgentAvatar initials={agentInitials} color="stone" size="sm" />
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
          {isAgent ? agent?.agentName ?? "Agent" : agent?.userName.split(" ")[0] ?? "User"} ·{" "}
          {item.time}
        </div>
      </div>
    </div>
  );
}

type TranscriptRequest = { id: string };
type TranscriptReply = {
  request: TranscriptRequest;
  attempt: number;
} & (
  | { state: "loaded"; items: TranscriptItem[] }
  | { state: "error" }
);

export function ConversationsView({
  page,
  filters,
  agentId,
}: {
  page: ConversationPage<ConversationInboxItem>;
  filters: ConversationListFilters;
  agentId?: string;
}) {
  const { items, total, limit, offset } = page;
  const { q, channel, outcome, sortOrder, includePreviews } = filters;
  const currentPage = Math.floor(offset / limit) + 1;
  const lastPage = Math.max(1, Math.ceil(total / limit));
  const [selectedId, setSelectedId] = React.useState(items[0]?.id ?? "");
  const [tab, setTab] = React.useState("transcript");
  const [pending, startTransition] = React.useTransition();
  const searchRef = React.useRef<HTMLInputElement>(null);
  const pathname = usePathname();
  const router = useRouter();
  const selected = items.find((item) => item.id === selectedId) ?? items[0];
  const id = selected?.id;
  const transcriptRequest = React.useMemo<TranscriptRequest | null>(
    () => id ? { id } : null,
    [page, id],
  );
  const [transcriptAttempt, retryTranscript] = React.useReducer((attempt: number) => attempt + 1, 0);
  const [transcriptReply, setTranscriptReply] = React.useState<TranscriptReply | null>(null);
  const currentReply = transcriptReply?.request === transcriptRequest &&
    transcriptReply.attempt === transcriptAttempt ? transcriptReply : null;
  const transcript = currentReply?.state === "loaded" ? currentReply.items : undefined;

  React.useEffect(() => {
    if (!transcriptRequest) return;
    const controller = new AbortController();
    void getConversationTranscript(transcriptRequest.id, controller.signal).then(
      (items) => {
        if (!controller.signal.aborted) {
          setTranscriptReply({ request: transcriptRequest, attempt: transcriptAttempt, state: "loaded", items });
        }
      },
      () => {
        if (!controller.signal.aborted) {
          setTranscriptReply({ request: transcriptRequest, attempt: transcriptAttempt, state: "error" });
        }
      },
    );
    return () => controller.abort();
  }, [transcriptRequest, transcriptAttempt]);

  function navigate(patch: Partial<ConversationListFilters>) {
    const next = { ...filters, page: 1, ...patch };
    const params = new URLSearchParams();
    if (next.page !== 1) params.set("page", String(next.page));
    if (next.q) params.set("q", next.q);
    if (next.channel !== "all") params.set("channel", next.channel);
    if (next.outcome !== "all") params.set("outcome", next.outcome);
    if (next.includePreviews) params.set("previews", "1");
    if (next.sortOrder === "oldest") params.set("sort", next.sortOrder);
    startTransition(() => {
      router.push(params.size ? `${pathname}?${params}` : pathname, { scroll: false });
    });
  }

  React.useEffect(() => {
    setTab("transcript");
  }, [selected?.id]);

  React.useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      const typing =
        target?.tagName === "INPUT" ||
        target?.tagName === "TEXTAREA" ||
        target?.tagName === "SELECT" ||
        target?.isContentEditable;

      if (event.key === "/" && !typing) {
        event.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (event.key === "Escape" && typing) {
        target?.blur();
        return;
      }
      if (typing || (event.key !== "ArrowDown" && event.key !== "ArrowUp")) {
        return;
      }
      if (items.length === 0) {
        return;
      }
      event.preventDefault();
      const currentIndex = items.findIndex((item) => item.id === selected?.id);
      const nextIndex =
        event.key === "ArrowDown"
          ? Math.min(items.length - 1, Math.max(0, currentIndex) + 1)
          : Math.max(0, (currentIndex < 0 ? 0 : currentIndex) - 1);
      setSelectedId(items[nextIndex].id);
    }

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [items, selected?.id]);

  function exportCsv() {
    const header = ["id", "user", "email", "agent", "channel", "outcome", "duration_sec", "cost"];
    const rows = items.map((item) => [
      item.id,
      item.userName,
      item.userEmail,
      item.agentName,
      item.channel,
      item.outcome,
      String(item.durationSec),
      String(item.cost),
    ]);
    const csv = [header, ...rows]
      .map((row) => row.map((cell) => `"${cell.replaceAll('"', '""')}"`).join(","))
      .join("\n");
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "conversations.csv";
    link.click();
    URL.revokeObjectURL(url);
    toast.success("Conversation page exported");
  }

  async function copyTranscript() {
    if (!transcript) return;
    const text = transcript
      .map((item) => `${item.role}: ${item.text}`)
      .join("\n");
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Transcript copied");
    } catch {
      toast.error("Could not copy the transcript");
    }
  }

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
              onClick={exportCsv}
              disabled={pending || items.length === 0}
            >
              <Download className="size-3.5" /> Export page
            </Button>
            {!agentId ? (
              <Button variant="secondary" size="sm" asChild>
                <Link href="/#conversation-analytics">
                  <BarChart3 className="size-3.5" /> Analytics
                </Link>
              </Button>
            ) : null}
          </>
        }
      />

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <form
          key={q}
          className="flex min-w-[220px] flex-1 items-center gap-1 sm:max-w-[360px]"
          onSubmit={(event) => {
            event.preventDefault();
            if (!pending) navigate({ q: String(new FormData(event.currentTarget).get("q") ?? "").trim() });
          }}
        >
          <Input
            ref={searchRef}
            name="q"
            defaultValue={q}
            maxLength={120}
            aria-label="Search conversations"
            placeholder="Search by user, summary, or ID..."
            className="h-8 text-xs"
          />
          <Button type="submit" variant="secondary" size="sm" aria-label="Search" disabled={pending}>
            <Search className="size-3.5" />
          </Button>
        </form>
        <Select
          value={channel}
          disabled={pending}
          onValueChange={(value) => navigate({ channel: value as ConversationListFilters["channel"] })}
        >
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
        <Select value={outcome} disabled={pending} onValueChange={(value) => navigate({ outcome: value })}>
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
        <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
          <input
            type="checkbox"
            checked={includePreviews}
            disabled={pending}
            onChange={(event) => navigate({ includePreviews: event.target.checked })}
          />
          Include previews
        </label>
        <span className="ml-auto hidden text-[10px] text-subtle-foreground sm:inline">
          {formatCurrency(items.reduce((sum, item) => sum + item.cost, 0))} on this page
        </span>
      </div>

      <Card className="overflow-hidden" aria-busy={pending}>
        <div className="grid lg:grid-cols-[350px_minmax(0,1fr)]">
          <div className="min-w-0 border-b border-border lg:border-b-0 lg:border-r">
            <div className="flex h-9 items-center justify-between border-b border-border px-3 text-[10px] font-medium uppercase tracking-wider text-subtle-foreground">
              <span aria-live="polite">
                {items.length ? `${offset + 1}–${offset + items.length} of ${total}` : `${total} results`}
              </span>
              <button
                type="button"
                disabled={pending}
                onClick={() => navigate({ sortOrder: sortOrder === "newest" ? "oldest" : "newest" })}
                className="flex items-center gap-1 normal-case tracking-normal text-muted-foreground hover:text-foreground"
              >
                {sortOrder === "newest" ? "Newest" : "Oldest"}
                <ChevronDown
                  className={cn(
                    "size-3 transition-transform",
                    sortOrder === "oldest" && "rotate-180"
                  )}
                />
              </button>
            </div>
            <div className="max-h-[320px] overflow-y-auto lg:max-h-[calc(100dvh-15.5rem)] lg:min-h-[520px]">
              {items.map((conversation) => {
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
                        {conversation.tags.includes("preview") ? (
                          <Badge variant="neutral" className="h-4">Preview</Badge>
                        ) : null}
                        <span className="ml-auto font-mono text-[9px] text-subtle-foreground">
                          {formatDuration(conversation.durationSec)}
                        </span>
                      </span>
                    </span>
                  </button>
                );
              })}
              {items.length === 0 ? (
                <div className="px-4 py-12 text-center">
                  <p className="text-xs font-medium">
                    {offset > 0 ? "No conversations on this page" : "No conversations found"}
                  </p>
                  <p className="mt-1 text-[11px] text-muted-foreground">
                    Try a different search or filter.
                  </p>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="mt-3"
                    disabled={pending}
                    onClick={() => navigate({ q: "", channel: "all", outcome: "all", includePreviews: false })}
                  >
                    Clear filters
                  </Button>
                </div>
              ) : null}
            </div>
            {offset > 0 || lastPage > 1 ? (
              <nav aria-label="Conversation pages" className="flex items-center justify-between gap-2 border-t border-border px-3 py-2">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={pending || currentPage <= 1}
                  onClick={() => navigate({ page: Math.min(currentPage - 1, lastPage) })}
                >
                  Previous
                </Button>
                <span className="text-[10px] text-muted-foreground">
                  {currentPage <= lastPage ? `Page ${currentPage} of ${lastPage}` : `${lastPage} available page${lastPage === 1 ? "" : "s"}`}
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={pending || currentPage >= lastPage}
                  onClick={() => navigate({ page: currentPage + 1 })}
                >
                  Next
                </Button>
              </nav>
            ) : null}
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
                    variant="secondary"
                    size="sm"
                    onClick={() => void copyTranscript()}
                    disabled={transcript === undefined}
                  >
                    <Download className="size-3.5" /> Copy transcript
                  </Button>
                </div>
              </div>

              <div className="border-b border-border px-4 py-2.5">
                <p className="text-[10px] text-muted-foreground">
                  Audio recordings are not stored for this conversation. The transcript below is
                  the full record of the session.
                </p>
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
                      {transcript === undefined ? (
                        currentReply?.state === "error" ? (
                          <div className="space-y-2 text-[11px] text-muted-foreground">
                            <p role="alert">Couldn’t load this transcript.</p>
                            <Button variant="secondary" size="xs" onClick={retryTranscript}>
                              Retry transcript
                            </Button>
                          </div>
                        ) : (
                          <p role="status" className="text-[11px] text-muted-foreground">Loading transcript…</p>
                        )
                      ) : transcript.length === 0 ? (
                        <p className="text-[11px] text-muted-foreground">No transcript was recorded.</p>
                      ) : (
                        transcript.map((item) => (
                          <TranscriptLine key={item.id} item={item} agent={selected} />
                        ))
                      )}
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
                        Evaluation scores are produced by the analysis module from the conversation
                        outcome, tone, and task completion signals.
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
            <div className="grid min-h-[520px] place-items-center p-8">
              <div className="text-center">
                <p className="text-sm font-medium">Select a conversation</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  Pick a call from the list to inspect the transcript. Use the arrow keys to move between conversations.
                </p>
              </div>
            </div>
          )}
        </div>
      </Card>
    </PageShell>
  );
}
