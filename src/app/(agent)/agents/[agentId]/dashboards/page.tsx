import { notFound } from "next/navigation";
import { ArrowUpRight, ChevronRight, Download, LayoutDashboard } from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { DashboardToolbar } from "@/components/dashboard/dashboard-toolbar";
import { AreaChart, Sparkline } from "@/components/common/charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getAgent } from "@/lib/mock-data";
import {
  getAgentAnalytics,
  getAgentFromApi,
  listConversations,
} from "@/lib/oneone-api";
import {
  formatAnalyticsDelta,
  formatAnalyticsValue,
  formatCurrency,
  formatDuration,
} from "@/lib/utils";

export default async function DashboardsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const apiAgent = await getAgentFromApi(agentId);
  const agent = apiAgent ?? getAgent(agentId);
  if (!agent) notFound();
  const [analytics, agentConversations] = await Promise.all([
    getAgentAnalytics(agent.id),
    listConversations(agent.id),
  ]);
  if (!analytics) notFound();
  const total = analytics.summary.totalCost;

  return (
    <PageShell>
      <PageHeader
        title="Dashboards"
        description="A flexible view of volume, cost, quality, and latency for this agent."
        actions={
          <>
            <Button variant="secondary" size="sm">
              <Download className="size-3.5" /> Export
            </Button>
            <Button variant="primary" size="sm">
              <LayoutDashboard className="size-3.5" /> Save view
            </Button>
          </>
        }
      />
      <DashboardToolbar />

      <div className="grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        {analytics.stats.map((stat) => (
          <div key={stat.key} className="bg-surface p-4">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 flex items-baseline justify-between gap-1">
              <span className="text-xl font-semibold tracking-[-0.03em]">
                {formatAnalyticsValue(stat)}
              </span>
              <span
                className={`text-[9px] ${
                  stat.positive ? "text-success" : "text-danger"
                }`}
              >
                {formatAnalyticsDelta(stat)}
              </span>
            </div>
            <Sparkline
              data={stat.history.length > 1 ? stat.history : [stat.value, stat.value]}
              className="mt-1.5 w-full opacity-70"
              color={stat.positive ? "#16803c" : "#b42318"}
            />
          </div>
        ))}
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.7fr)_minmax(320px,1fr)]">
        <Card>
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Volume and cost</CardTitle>
              <CardDescription>Conversations and spend over the selected period</CardDescription>
            </div>
            <Badge variant="success" dot>
              Live
            </Badge>
          </CardHeader>
          <CardContent>
            <div className="flex items-baseline gap-2">
              <span className="text-3xl font-semibold tracking-[-0.04em]">
                {analytics.summary.conversations.toLocaleString("en-US")}
              </span>
              <span className="text-xs text-muted-foreground">conversations</span>
              <span className="ml-auto font-mono text-[10px] text-muted-foreground">
                {formatCurrency(total)} total cost
              </span>
            </div>
            <AreaChart
              data={analytics.series.map((item) => item.conversations)}
              height={230}
              labels={false}
            />
            <div className="mt-2 flex justify-between px-1 text-[10px] text-subtle-foreground">
              {analytics.series.map((item) => (
                <span key={item.date}>{item.label}</span>
              ))}
            </div>
          </CardContent>
        </Card>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Saved views</CardTitle>
                <CardDescription>Shared with this workspace</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-1">
              {[
                { name: "Overview", detail: "Default agent health view", active: true },
                { name: "Cost review", detail: "Spend by model and channel" },
                { name: "Quality", detail: "Evaluations and sentiment" },
                { name: "Latency", detail: "STT, LLM, TTS p50/p95" },
              ].map((view) => (
                <button
                  key={view.name}
                  type="button"
                  className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left transition hover:bg-surface-subtle"
                >
                  <span className="grid size-6 place-items-center rounded-md border border-border bg-surface text-[9px] font-medium text-muted-foreground">
                    {view.name.slice(0, 1)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-[11px] font-medium">{view.name}</span>
                    <span className="block text-[9px] text-subtle-foreground">{view.detail}</span>
                  </span>
                  {view.active ? (
                    <span className="size-1.5 rounded-full bg-success" />
                  ) : (
                    <ChevronRight className="size-3 text-subtle-foreground" />
                  )}
                </button>
              ))}
            </CardContent>
          </Card>

          <div className="rounded-xl border border-border bg-surface p-4">
            <div className="flex items-center gap-2 text-xs font-medium">
              <ArrowUpRight className="size-3.5 text-[#6d4aff]" /> Build a custom view
            </div>
            <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
              Combine metrics, group by channel or model, and save the view for your team.
            </p>
            <Button variant="secondary" size="sm" className="mt-3">
              Create view
            </Button>
          </div>
        </div>
      </div>

      <Card className="mt-5">
        <CardHeader className="pb-1">
          <div>
            <CardTitle>Conversation log</CardTitle>
            <CardDescription>Latest activity for this agent</CardDescription>
          </div>
          <Badge variant="outline">{agentConversations.length} recent</Badge>
        </CardHeader>
        <div className="divide-y divide-border">
          {agentConversations.map((conversation) => (
            <div key={conversation.id} className="flex items-center gap-3 px-5 py-3">
              <span className="grid size-7 place-items-center rounded-full bg-surface-strong text-[9px] font-semibold text-muted-foreground">
                {conversation.userName
                  .split(" ")
                  .map((part) => part[0])
                  .join("")}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate text-xs font-medium">{conversation.userName}</span>
                  <Badge
                    variant={
                      conversation.outcome === "Booked"
                        ? "success"
                        : conversation.outcome === "Escalated"
                          ? "warning"
                          : "neutral"
                    }
                  >
                    {conversation.outcome}
                  </Badge>
                </div>
                <p className="truncate text-[10px] text-muted-foreground">
                  {conversation.summary}
                </p>
              </div>
              <div className="hidden items-center gap-5 sm:flex">
                <span className="text-[10px] text-muted-foreground">{conversation.channel}</span>
                <span className="font-mono text-[10px] text-muted-foreground">
                  {formatDuration(conversation.durationSec)}
                </span>
                <span className="font-mono text-[10px] text-muted-foreground">
                  {formatCurrency(conversation.cost)}
                </span>
              </div>
            </div>
          ))}
        </div>
      </Card>
    </PageShell>
  );
}
