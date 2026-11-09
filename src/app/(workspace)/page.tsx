import Link from "next/link";
import {
  ArrowUpRight,
  ChevronRight,
  CircleAlert,
  Clock3,
  Headphones,
  Plus,
  Sparkles,
} from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { ClickableCard } from "@astryxdesign/core/ClickableCard";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { PageShell } from "@/components/common/page-shell";
import { AreaChart, Sparkline } from "@/components/common/charts";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { AgentStatusBadge } from "@/components/common/status-badge";
import { CreateAgentButton } from "@/components/agents/create-agent-dialog";
import {
  RecentConversationsTable,
  type ConversationRow,
} from "@/components/dashboard/recent-conversations-table";
import { getAuthSession } from "@/lib/oneone-auth";
import {
  getIssueStats,
  getWorkspaceAnalytics,
  listAgents,
  listConversations,
  listIssues,
} from "@/lib/oneone-api";
import {
  formatAnalyticsDelta,
  formatAnalyticsValue,
  formatDuration,
} from "@/lib/utils";

export default async function HomePage() {
  const [analytics, agents, conversations, issues, issueStats, session] = await Promise.all([
    getWorkspaceAnalytics(),
    listAgents(),
    listConversations(),
    listIssues(),
    getIssueStats(),
    getAuthSession(),
  ]);
  const summary = analytics.summary;
  const recent = conversations.slice(0, 5);
  const rows: ConversationRow[] = recent.map((conversation) => ({
    id: conversation.id,
    conversation,
  }));
  const openIssues = issueStats.open + issueStats.investigating;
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
      <HStack justify="between" align="end" gap={4} className="flex-wrap">
        <VStack gap={1.5}>
          <HStack gap={2} align="center">
            <Text type="supporting">{workspaceName}</Text>
            {summary.activeConversations > 0 ? (
              <Badge
                variant="info"
                label={`${summary.activeConversations} live`}
              />
            ) : (
              <Badge variant="neutral" label="No live calls" />
            )}
          </HStack>
          <Heading level={1}>Good afternoon, {firstName}</Heading>
          <Text type="supporting">
            {summary.activeConversations} active conversation
            {summary.activeConversations === 1 ? "" : "s"}
            {summary.activeConversations > 0 && activeAgent
              ? ` · ${activeAgent.name}`
              : " · everything is quiet right now"}
          </Text>
        </VStack>
        <HStack gap={2} align="center">
          <Button
            label="View dashboards"
            variant="secondary"
            size="sm"
            icon={<ArrowUpRight className="size-3.5" />}
            href={activeAgent ? `/agents/${activeAgent.id}/dashboards` : "/agents"}
          />
          <CreateAgentButton />
        </HStack>
      </HStack>

      <Grid columns={{ minWidth: 176, max: 6 }} gap={3} className="mt-6">
        {analytics.stats.map((stat) => (
          <Card key={stat.key} padding={4}>
            <VStack gap={1.5}>
              <Text type="supporting">{stat.label}</Text>
              <HStack justify="between" align="end" gap={2}>
                <Text type="body" size="xl" weight="semibold">
                  {formatAnalyticsValue(stat)}
                </Text>
                <Badge
                  variant={stat.positive ? "success" : "error"}
                  label={formatAnalyticsDelta(stat)}
                />
              </HStack>
              <Sparkline
                data={stat.history.length > 1 ? stat.history : [stat.value, stat.value]}
                className="mt-1 w-full"
                color={
                  stat.positive
                    ? "var(--color-text-success)"
                    : "var(--color-text-error)"
                }
              />
            </VStack>
          </Card>
        ))}
      </Grid>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.9fr)_minmax(340px,1fr)]">
        <Card padding={5} className="min-w-0">
          <HStack justify="between" align="start" gap={3}>
            <VStack gap={0.5}>
              <Heading level={2}>Number of conversations</Heading>
              <Text type="supporting">
                {totalConversations} conversations in the last {analytics.days} days
                across all agents
              </Text>
            </VStack>
            <Badge
              variant={summary.conversationsChange >= 0 ? "success" : "error"}
              label={`${summary.conversationsChange >= 0 ? "+" : ""}${summary.conversationsChange}%`}
            />
          </HStack>
          <HStack gap={2} align="end" className="mt-4">
            <Text type="body" size="3xl" weight="semibold">
              {summary.conversations.toLocaleString("en-US")}
            </Text>
            <Text type="supporting">conversations</Text>
          </HStack>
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
          </div>
        </Card>

        <div className="grid gap-5">
          <Card padding={4}>
            <HStack justify="between" align="start" gap={2}>
              <VStack gap={0.5}>
                <Heading level={2}>Agent health</Heading>
                <Text type="supporting">Live status and 7-day performance</Text>
              </VStack>
              <Button
                label="All agents"
                variant="ghost"
                size="sm"
                href="/agents"
              />
            </HStack>
            <VStack gap={1} className="mt-3">
              {analytics.byAgent.map((agent) => {
                const health =
                  agent.conversations === 0 ? 0 : Math.min(100, agent.successRate);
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
            </VStack>
          </Card>

          <Card padding={4} variant="muted">
            <HStack gap={3} align="start">
              <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-warning-soft text-warning">
                <CircleAlert className="size-4" />
              </span>
              <div className="min-w-0 flex-1">
                <HStack justify="between" align="center" gap={2}>
                  <Heading level={3}>Needs attention</Heading>
                  <Badge variant="warning" label={`${openIssues} open`} />
                </HStack>
                <Text type="supporting" className="mt-1 block">
                  {issues[0]?.title ?? "No open issues. Your agents are running cleanly."}
                </Text>
                <Link
                  href="/issues"
                  className="mt-2 inline-flex items-center gap-1 text-[11px] font-medium text-foreground hover:underline"
                >
                  Review issues <ChevronRight className="size-3" />
                </Link>
              </div>
            </HStack>
          </Card>
        </div>
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.9fr)_minmax(340px,1fr)]">
        <Card padding={0} className="min-w-0">
          <HStack justify="between" align="start" gap={3} padding={4}>
            <VStack gap={0.5}>
              <Heading level={2}>Recent conversations</Heading>
              <Text type="supporting">Latest activity across your workspace</Text>
            </VStack>
            <Button
              label="View all"
              variant="secondary"
              size="sm"
              icon={<ChevronRight className="size-3.5" />}
              href="/conversations"
            />
          </HStack>
          <RecentConversationsTable rows={rows} />
        </Card>

        <Card padding={4} className="min-w-0">
          <VStack gap={0.5}>
            <Heading level={2}>Overall performance</Heading>
            <Text type="supporting">Last 7 days, all agents</Text>
          </VStack>
          <VStack gap={4} className="mt-4">
            <div>
              <HStack justify="between" align="end">
                <Text type="supporting">Success rate</Text>
                <Text type="body" size="xl" weight="semibold">
                  {summary.successRate}%
                </Text>
              </HStack>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-strong">
                <div
                  className="h-full rounded-full bg-foreground"
                  style={{ width: `${summary.successRate}%` }}
                />
              </div>
              <Text type="supporting" className="mt-1.5 block">
                {Math.round((summary.conversations * summary.successRate) / 100)}{" "}
                successful of {summary.conversations} conversations
              </Text>
            </div>
            <div className="border-t border-border pt-4">
              <HStack justify="between" align="end">
                <Text type="supporting">Average CSAT</Text>
                <Text type="body" size="xl" weight="semibold">
                  {summary.csat.toFixed(2)}
                </Text>
              </HStack>
              <HStack gap={1} align="center" className="mt-2">
                {Array.from({ length: 5 }).map((_, index) => (
                  <span
                    key={index}
                    className={
                      index < Math.round(summary.csat)
                        ? "text-sm text-[var(--color-text-warning)]"
                        : "text-sm text-[var(--color-border-emphasized)]"
                    }
                  >
                    ★
                  </span>
                ))}
                <Text type="supporting" className="ml-1">
                  from {summary.conversations} conversations
                </Text>
              </HStack>
            </div>
            <div className="grid grid-cols-2 gap-3 border-t border-border pt-4">
              <div>
                <HStack gap={1.5} align="center">
                  <Clock3 className="size-3 text-subtle-foreground" />
                  <Text type="supporting">Avg. duration</Text>
                </HStack>
                <Text type="body" weight="semibold" className="mt-1 block">
                  {formatDuration(Math.round(summary.avgDurationSec))}
                </Text>
              </div>
              <div>
                <HStack gap={1.5} align="center">
                  <Headphones className="size-3 text-subtle-foreground" />
                  <Text type="supporting">Calls</Text>
                </HStack>
                <Text type="body" weight="semibold" className="mt-1 block">
                  {summary.calls ? `${summary.connectRate}%` : "—"}
                </Text>
              </div>
            </div>
          </VStack>
        </Card>
      </div>

      <HStack justify="between" align="end" className="mt-7">
        <VStack gap={0.5}>
          <Heading level={2}>Your agents</Heading>
          <Text type="supporting">
            {agents.filter((agent) => agent.status === "active").length} live ·{" "}
            {agents.length} total
          </Text>
        </VStack>
        <Button
          label="Manage agents"
          variant="ghost"
          size="sm"
          icon={<ChevronRight className="size-3.5" />}
          href="/agents"
        />
      </HStack>
      <Grid columns={{ minWidth: 240, max: 4 }} gap={3} className="mt-3">
        {agents.map((agent) => (
          <ClickableCard
            key={agent.id}
            label={agent.name}
            href={`/agents/${agent.id}`}
            padding={4}
          >
            <HStack gap={3} align="start">
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="md"
                status={agent.status}
              />
              <div className="min-w-0 flex-1">
                <HStack justify="between" align="start" gap={2}>
                  <Text type="label" maxLines={1}>
                    {agent.name}
                  </Text>
                  <ArrowUpRight className="mt-0.5 size-3.5 shrink-0 text-subtle-foreground" />
                </HStack>
                <HStack gap={1.5} align="center" className="mt-1">
                  <AgentStatusBadge status={agent.status} />
                  <Text type="supporting" maxLines={1}>
                    {agent.voiceName}
                  </Text>
                </HStack>
              </div>
            </HStack>
            <Text type="supporting" maxLines={2} className="mt-3 block min-h-8">
              {agent.description}
            </Text>
            <HStack
              justify="between"
              align="center"
              className="mt-3 border-t border-border pt-2.5"
            >
              <Text type="supporting">
                <span className="font-medium text-foreground">
                  {analyticsByAgent.get(agent.id)?.conversations ??
                    agent.metrics.conversations}
                </span>{" "}
                conversations
              </Text>
              <Text type="supporting">
                {analyticsByAgent.get(agent.id)?.successRate ??
                  agent.metrics.successRate}
                % success
              </Text>
            </HStack>
          </ClickableCard>
        ))}
        <ClickableCard
          label="Manage agents"
          href="/agents"
          padding={4}
          variant="muted"
          className="min-h-[155px]"
        >
          <VStack gap={2} align="center" justify="center" height="100%">
            <span className="grid size-8 place-items-center rounded-full border border-border bg-surface">
              <Plus className="size-4" />
            </span>
            <Text type="label">Manage agents</Text>
            <Text type="supporting">Create, configure, and monitor</Text>
          </VStack>
        </ClickableCard>
      </Grid>

      <Grid columns={{ minWidth: 240, max: 3 }} gap={3} className="mt-7">
        <Card padding={4}>
          <HStack gap={3} align="start">
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[var(--color-accent-muted)] text-foreground">
              <Sparkles className="size-4" />
            </span>
            <VStack gap={0.5}>
              <Text type="label">Live analytics</Text>
              <Text type="supporting">
                Metrics are computed by the API from your workspace&apos;s
                conversation rollups.
              </Text>
            </VStack>
          </HStack>
        </Card>
        <Card padding={4}>
          <HStack gap={3} align="start">
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[var(--color-info-muted)] text-[var(--color-text-info)]">
              <Headphones className="size-4" />
            </span>
            <VStack gap={0.5}>
              <Text type="label">Open-source voice stack</Text>
              <Text type="supporting">
                The server exposes its Flite voice catalog. Attach a carrier to
                place real calls.
              </Text>
            </VStack>
          </HStack>
        </Card>
        <Card padding={4}>
          <HStack gap={3} align="start">
            <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-[var(--color-success-muted)] text-[var(--color-text-success)]">
              <CircleAlert className="size-4" />
            </span>
            <VStack gap={0.5}>
              <Text type="label">Workspace access</Text>
              <Text type="supporting">
                Anyone can create a workspace. Add teammates and manage their
                roles from workspace settings.
              </Text>
            </VStack>
          </HStack>
        </Card>
      </Grid>
    </PageShell>
  );
}
