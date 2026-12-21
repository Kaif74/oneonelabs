import Link from "next/link";
import { Suspense } from "react";
import {
  ArrowUpRight,
  ChevronRight,
  CircleAlert,
  Clock3,
  Headphones,
  Plus,
  Sparkles,
} from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { AnchoredCardTitle } from "@/components/common/anchored-card-title";
import { LinkTabs, type NavTab } from "@/components/common/nav-tabs";
import { AreaChart, Sparkline } from "@/components/common/charts";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { AgentStatusBadge } from "@/components/common/status-badge";
import { ChannelBadge } from "@/components/common/channel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { CreateAgentButton } from "@/components/agents/create-agent-dialog";
import { getServerAuthSession } from "@/lib/oneone-api-server";
import {
  getIssueStats,
  getWorkspaceAnalytics,
  listAgents,
  listRecentConversations,
  listIssues,
} from "@/lib/oneone-api";
import {
  formatAnalyticsDelta,
  formatAnalyticsValue,
  formatCurrency,
  formatDuration,
} from "@/lib/utils";

const tabs: NavTab[] = [
  { label: "General", href: "/" },
  { label: "Agents", href: "/agents" },
  { label: "Conversations", href: "/conversations" },
  { label: "Issues", href: "/issues" },
  { label: "Voices", href: "/voices" },
  { label: "Phone Numbers", href: "/phone-numbers" },
  { label: "Tools", href: "/tools" },
  { label: "Knowledge Base", href: "/knowledge-base" },
  { label: "Integrations", href: "/integrations" },
  { label: "Settings", href: "/settings" },
];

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

function loadIssueCard() {
  return Promise.allSettled([listIssues(), getIssueStats()] as const);
}

function NeedsAttentionCard({
  loading = false,
  openIssues = null,
  title,
}: {
  loading?: boolean;
  openIssues?: number | null;
  title: string;
}) {
  return (
    <Card aria-busy={loading || undefined} className="min-w-0 border-[#f0ddbd] bg-[#fffbf3]">
      <CardContent className="flex items-start gap-3 p-4">
        <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-[#f0ddbd] bg-[#fff5e4] text-warning">
          <CircleAlert className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-xs font-semibold">Needs attention</h3>
            <Badge variant={openIssues === null ? "neutral" : "warning"}>
              {loading ? "Loading" : openIssues === null ? "Unavailable" : openIssues + " open"}
            </Badge>
          </div>
          <p
            className="mt-1 line-clamp-2 h-[3.25em] text-[11px] leading-relaxed text-muted-foreground [overflow-wrap:anywhere]"
            title={loading ? undefined : title}
          >
            {title}
          </p>
          <Link
            href="/issues"
            className="mt-2 inline-flex items-center gap-1 text-[11px] font-medium text-foreground hover:underline"
          >
            Review issues <ChevronRight className="size-3" />
          </Link>
        </div>
      </CardContent>
    </Card>
  );
}

async function NeedsAttention({ issuesForCard }: {
  issuesForCard: ReturnType<typeof loadIssueCard>;
}) {
  const [issues, stats] = await issuesForCard;
  const counts = stats.status === "fulfilled" ? stats.value : null;
  const open = counts?.open;
  const investigating = counts?.investigating;
  // Missing or malformed counts are unknown, not a verified zero.
  const openIssues = typeof open === "number" && typeof investigating === "number" &&
    Number.isSafeInteger(open) && Number.isSafeInteger(investigating) &&
    open >= 0 && investigating >= 0 && Number.isSafeInteger(open + investigating)
    ? open + investigating
    : null;
  const latestTitle = issues.status === "fulfilled" ? issues.value[0]?.title : undefined;
  const title = latestTitle ?? (issues.status === "fulfilled" && openIssues === 0
    ? "No open issues. Your agents are running cleanly."
    : "Issue details unavailable.");
  return <NeedsAttentionCard openIssues={openIssues} title={title} />;
}

export default async function HomePage() {
  // Start the issue requests with the other Home data, but let only their card wait.
  const issuesForCard = loadIssueCard();
  const [analytics, agents, recent, { session }] = await Promise.all([
    getWorkspaceAnalytics(),
    listAgents(),
    listRecentConversations(5),
    getServerAuthSession(),
  ]);
  const summary = analytics.summary;
  const workspaceName = session?.workspace.name ?? "Workspace";
  const firstName = session?.user.name.trim().split(/\s+/)[0] ?? "there";
  const totalConversations = summary.conversations;
  const analyticsByAgent = new Map(
    analytics.byAgent.map((agent) => [agent.id, agent])
  );
  const activeAgent =
    analytics.byAgent.find((agent) => agent.status === "active") ?? agents[0];
  const peak = analytics.series.reduce(
    (best, point) => (point.conversations > best.conversations ? point : best),
    analytics.series[0]
  );

  return (
    <PageShell>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <Link
            href="/conversations"
            className="inline-flex h-7 items-center gap-2 rounded-full border border-border bg-surface px-3 text-[11px] text-muted-foreground shadow-[0_1px_1px_rgba(20,20,19,0.02)] transition hover:border-border-strong hover:text-foreground"
          >
            <span className="relative flex size-1.5">
              <span className="absolute inline-flex size-full animate-ping rounded-full bg-success opacity-60" />
              <span className="relative inline-flex size-1.5 rounded-full bg-success" />
            </span>
            {summary.activeConversations} active conversation
            {summary.activeConversations === 1 ? "" : "s"}
            {summary.activeConversations > 0 && activeAgent ? (
              <span className="text-subtle-foreground">· {activeAgent.name}</span>
            ) : null}
            <ChevronRight className="size-3" />
          </Link>
          <p className="mt-6 text-[11px] font-medium text-muted-foreground">
            {workspaceName}
          </p>
          <h1 className="mt-1 text-[28px] font-semibold leading-8 tracking-[-0.035em]">
            Good afternoon, {firstName}
          </h1>
        </div>
        <div className="hidden items-center gap-2 sm:flex">
          <Button variant="secondary" size="sm" asChild>
            <Link href={activeAgent ? `/agents/${activeAgent.id}/dashboards` : "/agents"}>
              View dashboards <ArrowUpRight className="size-3.5" />
            </Link>
          </Button>
          <CreateAgentButton />
        </div>
      </div>

      <div className="mt-6">
        <LinkTabs tabs={tabs} active="General" />
      </div>

      <div className="grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        {analytics.stats.map((stat) => (
          <div key={stat.key} className="bg-surface p-4">
            <div className="text-[11px] font-medium text-muted-foreground">{stat.label}</div>
            <div className="mt-1.5 flex items-end justify-between gap-2">
              <span className="text-[22px] font-semibold leading-7 tracking-[-0.03em]">
                {formatAnalyticsValue(stat)}
              </span>
              <span
                className={
                  stat.positive
                    ? "rounded bg-success-soft px-1.5 py-0.5 text-[10px] font-medium text-success"
                    : "rounded bg-danger-soft px-1.5 py-0.5 text-[10px] font-medium text-danger"
                }
              >
                {formatAnalyticsDelta(stat)}
              </span>
            </div>
            <Sparkline
              data={stat.history.length > 1 ? stat.history : [stat.value, stat.value]}
              className="mt-2 w-full opacity-80"
              color={stat.positive ? "#16803c" : "#b42318"}
            />
          </div>
        ))}
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.9fr)_minmax(340px,1fr)]">
        <Card className="min-w-0">
          <CardHeader className="pb-2">
            <div>
              <AnchoredCardTitle id="conversation-analytics">
                Number of conversations
              </AnchoredCardTitle>
              <CardDescription>
                {totalConversations} conversations in the last {analytics.days} days across all agents
              </CardDescription>
            </div>
            <div className="flex items-center gap-2">
              <Badge variant={summary.conversationsChange >= 0 ? "success" : "danger"} dot>
                {summary.conversationsChange >= 0 ? "+" : ""}
                {summary.conversationsChange}%
              </Badge>
              <span className="font-mono text-[10px] text-subtle-foreground">{analytics.days}d</span>
            </div>
          </CardHeader>
          <CardContent>
            <div className="flex items-baseline gap-2">
              <span className="text-3xl font-semibold tracking-[-0.04em]">
                {summary.conversations.toLocaleString("en-US")}
              </span>
              <span className="text-xs text-muted-foreground">conversations</span>
            </div>
            <div className="mt-4">
              <AreaChart
                data={analytics.series.map((item) => item.conversations)}
                height={208}
                labels={false}
              />
              <div className="mt-2 flex justify-between px-1 text-[10px] text-subtle-foreground">
                {analytics.series.map((item) => (
                  <span key={item.date}>{item.label}</span>
                ))}
              </div>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-2 border-t border-border pt-3 text-[11px] text-muted-foreground">
              <span>
                Avg. per day{" "}
                <span className="font-medium text-foreground">
                  {(summary.conversations / Math.max(1, analytics.days)).toFixed(1)}
                </span>
              </span>
              <span>
                Peak{" "}
                <span className="font-medium text-foreground">
                  {peak?.label} · {peak?.conversations}
                </span>
              </span>
              <span>
                Conversion{" "}
                <span className="font-medium text-foreground">{summary.successRate}%</span>
              </span>
              <span className="ml-auto flex items-center gap-1.5">
                <span className="size-1.5 rounded-full bg-foreground" /> Conversations
              </span>
            </div>
          </CardContent>
        </Card>

        <div className="grid gap-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Agent health</CardTitle>
                <CardDescription>Live status and 7-day performance</CardDescription>
              </div>
              <Button variant="ghost" size="sm" asChild>
                <Link href="/agents">All agents</Link>
              </Button>
            </CardHeader>
            <CardContent className="space-y-3">
              {analytics.byAgent.map((agent) => {
                const health =
                  agent.conversations === 0
                    ? 0
                    : Math.min(100, agent.successRate);
                return (
                  <Link
                    key={agent.id}
                    href={`/agents/${agent.id}`}
                    className="group flex items-center gap-3 rounded-lg px-1.5 py-1.5 transition hover:bg-surface-subtle"
                  >
                    <AgentAvatar
                      initials={agent.initials}
                      color={agent.color}
                      size="sm"
                      status={agent.status}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-xs font-medium group-hover:underline">
                          {agent.name}
                        </span>
                        <span className="font-mono text-[10px] text-muted-foreground">
                          {agent.conversations}
                        </span>
                      </div>
                      <div className="mt-1 flex items-center gap-2">
                        <div className="h-1 flex-1 overflow-hidden rounded-full bg-surface-strong">
                          <div
                            className="h-full rounded-full bg-foreground/75"
                            style={{ width: `${health}%` }}
                          />
                        </div>
                        <span className="w-8 text-right font-mono text-[9px] text-subtle-foreground">
                          {health}%
                        </span>
                      </div>
                    </div>
                  </Link>
                );
              })}
            </CardContent>
          </Card>

          <Suspense fallback={<NeedsAttentionCard loading title="Loading issue status…" />}>
            <NeedsAttention issuesForCard={issuesForCard} />
          </Suspense>
        </div>
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.9fr)_minmax(340px,1fr)]">
        <Card className="min-w-0">
          <CardHeader className="pb-1">
            <div>
              <CardTitle>Recent conversations</CardTitle>
              <CardDescription>Latest activity across your workspace</CardDescription>
            </div>
            <Button variant="secondary" size="sm" asChild>
              <Link href="/conversations">
                View all <ChevronRight className="size-3.5" />
              </Link>
            </Button>
          </CardHeader>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] border-collapse text-left">
              <thead>
                <tr className="border-b border-border text-[10px] uppercase tracking-[0.07em] text-subtle-foreground">
                  <th className="px-5 py-2.5 font-medium">User</th>
                  <th className="px-3 py-2.5 font-medium">Agent</th>
                  <th className="px-3 py-2.5 font-medium">Channel</th>
                  <th className="px-3 py-2.5 font-medium">Outcome</th>
                  <th className="px-3 py-2.5 font-medium">Duration</th>
                  <th className="px-3 py-2.5 text-right font-medium">Cost</th>
                  <th className="px-5 py-2.5 text-right font-medium">Started</th>
                </tr>
              </thead>
              <tbody>
                {recent.map((conversation) => (
                  <tr
                    key={conversation.id}
                    className="group border-b border-border last:border-0 hover:bg-surface-subtle/60"
                  >
                    <td className="px-5 py-3">
                      <Link
                        href={`/agents/${conversation.agentId}/conversations`}
                        className="flex items-center gap-2.5"
                      >
                        <span className="grid size-6 place-items-center rounded-full bg-surface-strong text-[9px] font-semibold text-muted-foreground">
                          {conversation.userName
                            .split(" ")
                            .map((part) => part[0])
                            .join("")}
                        </span>
                        <span>
                          <span className="block text-xs font-medium group-hover:underline">
                            {conversation.userName}
                          </span>
                          <span className="block text-[10px] text-subtle-foreground">
                            {conversation.id}
                          </span>
                        </span>
                      </Link>
                    </td>
                    <td className="px-3 py-3 text-xs text-muted-foreground">
                      {conversation.agentName}
                    </td>
                    <td className="px-3 py-3">
                      <ChannelBadge channel={conversation.channel} />
                    </td>
                    <td className="px-3 py-3">
                      <Badge variant={outcomeVariant[conversation.outcome] ?? "neutral"}>
                        {conversation.outcome}
                      </Badge>
                    </td>
                    <td className="px-3 py-3 font-mono text-[11px] text-muted-foreground">
                      {formatDuration(conversation.durationSec)}
                    </td>
                    <td className="px-3 py-3 text-right font-mono text-[11px] text-muted-foreground">
                      {formatCurrency(conversation.cost)}
                    </td>
                    <td className="px-5 py-3 text-right text-[11px] text-subtle-foreground">
                      {conversation.startedAt}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>

        <Card className="min-w-0">
          <CardHeader className="pb-3">
            <div>
              <CardTitle>Overall performance</CardTitle>
              <CardDescription>Last 7 days, all agents</CardDescription>
            </div>
          </CardHeader>
          <CardContent className="space-y-5">
            <div>
              <div className="flex items-end justify-between">
                <span className="text-xs text-muted-foreground">Success rate</span>
                <span className="text-xl font-semibold tracking-[-0.03em]">
                  {summary.successRate}%
                </span>
              </div>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-strong">
                <div
                  className="h-full rounded-full bg-foreground"
                  style={{ width: `${summary.successRate}%` }}
                />
              </div>
              <p className="mt-1.5 text-[10px] text-subtle-foreground">
                {Math.round((summary.conversations * summary.successRate) / 100)} successful
                of {summary.conversations} conversations
              </p>
            </div>
            <div className="border-t border-border pt-4">
              <div className="flex items-end justify-between">
                <span className="text-xs text-muted-foreground">Average CSAT</span>
                <span className="text-xl font-semibold tracking-[-0.03em]">
                  {summary.csat.toFixed(2)}
                </span>
              </div>
              <div className="mt-2 flex items-center gap-1">
                {Array.from({ length: 5 }).map((_, index) => (
                  <span
                    key={index}
                    className={
                      index < Math.round(summary.csat)
                        ? "text-sm text-[#f2b84b]"
                        : "text-sm text-[#e5c98f]"
                    }
                  >
                    ★
                  </span>
                ))}
                <span className="ml-1 text-[10px] text-subtle-foreground">
                  from {summary.conversations} conversations
                </span>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3 border-t border-border pt-4">
              <div>
                <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-subtle-foreground">
                  <Clock3 className="size-3" /> Avg. duration
                </div>
                <div className="mt-1 text-base font-semibold">
                  {formatDuration(Math.round(summary.avgDurationSec))}
                </div>
              </div>
              <div>
                <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider text-subtle-foreground">
                  <Headphones className="size-3" /> Calls
                </div>
                <div className="mt-1 text-base font-semibold">
                  {summary.calls ? `${summary.connectRate}%` : "—"}
                </div>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>

      <div className="mt-7 flex items-end justify-between">
        <div>
          <h2 className="text-[13px] font-semibold tracking-[-0.01em]">Your agents</h2>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {agents.filter((agent) => agent.status === "active").length} live ·{" "}
            {agents.length} total
          </p>
        </div>
        <Button variant="ghost" size="sm" asChild>
          <Link href="/agents">
            Manage agents <ChevronRight className="size-3.5" />
          </Link>
        </Button>
      </div>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {agents.map((agent) => (
          <Link
            key={agent.id}
            href={`/agents/${agent.id}`}
            className="group rounded-xl border border-border bg-surface p-4 transition hover:border-border-strong hover:shadow-[0_8px_24px_-18px_rgba(20,20,19,0.3)]"
          >
            <div className="flex items-start gap-3">
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="md"
                status={agent.status}
              />
              <div className="min-w-0 flex-1">
                <div className="flex items-start justify-between gap-2">
                  <div className="truncate text-xs font-semibold group-hover:underline">
                    {agent.name}
                  </div>
                  <ArrowUpRight className="mt-0.5 size-3.5 shrink-0 text-subtle-foreground opacity-0 transition group-hover:opacity-100" />
                </div>
                <div className="mt-0.5 flex items-center gap-1.5">
                  <AgentStatusBadge status={agent.status} />
                  <span className="text-[10px] text-subtle-foreground">
                    {agent.voiceName}
                  </span>
                </div>
              </div>
            </div>
            <p className="mt-3 line-clamp-2 min-h-8 text-[11px] leading-relaxed text-muted-foreground">
              {agent.description}
            </p>
            <div className="mt-3 flex items-center justify-between border-t border-border pt-2.5">
              <span className="text-[10px] text-subtle-foreground">
                <span className="font-medium text-foreground">
                  {analyticsByAgent.get(agent.id)?.conversations ??
                    agent.metrics.conversations}
                </span>{" "}
                conversations
              </span>
              <span className="text-[10px] text-subtle-foreground">
                {analyticsByAgent.get(agent.id)?.successRate ??
                  agent.metrics.successRate}
                % success
              </span>
            </div>
          </Link>
        ))}
        <Link
          href="/agents"
          className="flex min-h-[155px] flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border-strong bg-surface-subtle/50 p-4 text-muted-foreground transition hover:border-[#c4c3bd] hover:bg-surface-subtle hover:text-foreground"
        >
          <span className="grid size-8 place-items-center rounded-full border border-border bg-surface">
            <Plus className="size-4" />
          </span>
          <span className="text-xs font-medium">Manage agents</span>
          <span className="text-[10px] text-subtle-foreground">
            Create, configure, and monitor
          </span>
        </Link>
      </div>

      <div className="mt-7 grid gap-3 rounded-xl border border-border bg-surface p-4 sm:grid-cols-3">
        <div className="flex items-start gap-3">
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[#f4eeff] text-[#6d3fc0]">
            <Sparkles className="size-4" />
          </span>
          <div>
            <div className="text-xs font-medium">Live analytics</div>
            <p className="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
              Metrics are computed by the API from your workspace&apos;s conversation rollups.
            </p>
          </div>
        </div>
        <div className="flex items-start gap-3">
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[#eef3ff] text-[#2d5bb8]">
            <Headphones className="size-4" />
          </span>
          <div>
            <div className="text-xs font-medium">Open-source voice stack</div>
            <p className="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
              The server exposes its Flite voice catalog. Attach a carrier to place real calls.
            </p>
          </div>
        </div>
        <div className="flex items-start gap-3">
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[#eef7ef] text-[#237a43]">
            <CircleAlert className="size-4" />
          </span>
          <div>
            <div className="text-xs font-medium">Workspace access</div>
            <p className="mt-0.5 text-[11px] leading-relaxed text-muted-foreground">
              Anyone can create a workspace. Add teammates and manage their roles from workspace settings.
            </p>
          </div>
        </div>
      </div>
    </PageShell>
  );
}
