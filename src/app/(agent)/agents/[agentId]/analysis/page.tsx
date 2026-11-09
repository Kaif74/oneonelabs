import Link from "next/link";
import { notFound } from "next/navigation";
import { ArrowDownRight, ArrowUpRight, ChevronRight, Clock3, Minus, ThumbsDown, ThumbsUp } from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AreaChart, DonutChart } from "@/components/common/charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getAgentAnalytics, getAgentFromApi } from "@/lib/oneone-api";
import { formatCurrency, formatDuration } from "@/lib/utils";

export default async function AnalysisPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  const analytics = await getAgentAnalytics(agent.id);
  if (!analytics) notFound();
  const summary = analytics.summary;
  const maxTopic = Math.max(1, ...analytics.topics.map((topic) => topic.count));
  const costColors = [
    "bg-foreground",
    "bg-blue-vivid",
    "bg-teal-vivid",
    "bg-yellow-vivid",
    "bg-border-strong",
  ];
  const outcomeColors = [
    "var(--color-text-primary)",
    "var(--color-text-blue)",
    "var(--color-text-teal)",
    "var(--color-text-yellow)",
    "var(--color-text-gray)",
    "var(--color-text-red)",
  ];

  return (
    <PageShell>
      <PageHeader
        title="Analysis"
        description="Understand outcomes, quality, cost, and the topics driving your calls."
        actions={<Badge variant="outline">Last {analytics.days} days</Badge>}
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 xl:grid-cols-4">
        {[
          {
            label: "Resolution rate",
            value: `${summary.successRate}%`,
            delta: `${summary.successChange >= 0 ? "+" : ""}${summary.successChange}%`,
            positive: summary.successChange >= 0,
          },
          {
            label: "Avg. duration",
            value: formatDuration(Math.round(summary.avgDurationSec)),
            delta: `${summary.durationChange >= 0 ? "+" : ""}${summary.durationChange}%`,
            positive: summary.durationChange <= 0,
          },
          {
            label: "Average CSAT",
            value: summary.csat.toFixed(2),
            delta: `${summary.csatChange >= 0 ? "+" : ""}${summary.csatChange}`,
            positive: summary.csatChange >= 0,
          },
          {
            label: "Total cost",
            value: formatCurrency(summary.totalCost),
            delta: `${summary.costChange >= 0 ? "+" : ""}${summary.costChange}%`,
            positive: summary.costChange <= 0,
          },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
              {stat.label}
            </div>
            <div className="mt-1 flex items-center gap-2">
              <span className="text-xl font-semibold tracking-[-0.03em]">{stat.value}</span>
              <span
                className={
                  stat.positive
                    ? "flex items-center gap-0.5 text-[10px] text-success"
                    : "flex items-center gap-0.5 text-[10px] text-danger"
                }
              >
                {stat.positive ? (
                  <ArrowUpRight className="size-3" />
                ) : (
                  <ArrowDownRight className="size-3" />
                )}
                {stat.delta}
              </span>
            </div>
            <div className="mt-0.5 text-[10px] text-muted-foreground">vs. previous period</div>
          </div>
        ))}
      </div>

      <div className="grid gap-5 xl:grid-cols-2">
        <Card>
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Outcomes</CardTitle>
              <CardDescription>How conversations ended, last 7 days</CardDescription>
            </div>
            <Badge variant="success">{summary.successRate}% resolved</Badge>
          </CardHeader>
          <CardContent>
            <DonutChart
              segments={analytics.outcomes.map((item, index) => ({
                label: item.label,
                value: item.value,
                color: outcomeColors[index % outcomeColors.length],
              }))}
              total={Math.max(1, summary.conversations)}
              label="conversations"
            />
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Sentiment</CardTitle>
              <CardDescription>Caller sentiment inferred from transcript</CardDescription>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            {[
              { label: "Positive", value: analytics.sentiment.positive, icon: ThumbsUp, tone: "text-success", bar: "bg-success" },
              { label: "Neutral", value: analytics.sentiment.neutral, icon: Minus, tone: "text-muted-foreground", bar: "bg-border-strong" },
              { label: "Negative", value: analytics.sentiment.negative, icon: ThumbsDown, tone: "text-danger", bar: "bg-danger" },
            ].map((item) => {
              const Icon = item.icon;
              return (
                <div key={item.label}>
                  <div className="mb-1.5 flex items-center gap-2 text-[11px]">
                    <Icon className={`size-3.5 ${item.tone}`} />
                    <span className="flex-1 text-muted-foreground">{item.label}</span>
                    <span className="font-mono text-[10px]">{item.value}%</span>
                  </div>
                  <div className="h-1.5 overflow-hidden rounded-full bg-surface-strong">
                    <div className={`h-full rounded-full ${item.bar}`} style={{ width: `${item.value}%` }} />
                  </div>
                </div>
              );
            })}
            <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-[10px] leading-relaxed text-muted-foreground">
              Sentiment is inferred from transcript tone and outcome signals. Negative
              conversations are routed to review when a human escalation is detected.
            </div>
          </CardContent>
        </Card>
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.35fr)_minmax(320px,1fr)]">
        <Card>
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Quality trend</CardTitle>
              <CardDescription>Success rate over the last {analytics.days} days</CardDescription>
            </div>
            <span className="text-lg font-semibold tracking-[-0.03em]">
              {summary.successRate}%
            </span>
          </CardHeader>
          <CardContent>
            <AreaChart
              data={analytics.series.map((point) => point.successRate)}
              height={170}
              labels={false}
              color="var(--color-text-purple)"
            />
            <div className="mt-2 flex justify-between px-1 text-[10px] text-subtle-foreground">
              {analytics.series.map((point) => (
                <span key={point.date}>{point.label}</span>
              ))}
            </div>
            <div className="mt-4 grid grid-cols-3 gap-3 border-t border-border pt-3">
              {[
                { label: "Test pass rate", value: `${summary.testPassRate}%` },
                { label: "Tool errors", value: `${summary.toolErrorRate}%` },
                { label: "Channels", value: `${summary.channels}` },
              ].map((item) => (
                <div key={item.label}>
                  <div className="text-[9px] uppercase tracking-wider text-subtle-foreground">
                    {item.label}
                  </div>
                  <div className="mt-0.5 text-sm font-semibold">{item.value}</div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Top topics</CardTitle>
              <CardDescription>Clustered from recent transcripts</CardDescription>
            </div>
          </CardHeader>
          <CardContent className="space-y-2.5">
            {analytics.topics.map((topic) => (
              <div key={topic.label} className="flex items-center gap-2 text-[11px]">
                <span className="w-32 truncate text-muted-foreground">{topic.label}</span>
                <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-strong">
                  <div
                    className="h-full rounded-full bg-foreground/75"
                    style={{ width: `${(topic.count / maxTopic) * 100}%` }}
                  />
                </div>
                <span className="w-6 text-right font-mono text-[10px]">{topic.count}</span>
                <span
                  className={
                    topic.change >= 0
                      ? "w-8 text-right text-[9px] text-success"
                      : "w-8 text-right text-[9px] text-danger"
                  }
                >
                  {topic.change >= 0 ? "+" : ""}
                  {topic.change}
                </span>
              </div>
            ))}
          </CardContent>
        </Card>
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
        <Card>
          <CardHeader className="pb-1">
            <div>
              <CardTitle>Recent evaluations</CardTitle>
              <CardDescription>Scored automatically after each call</CardDescription>
            </div>
            <Button variant="secondary" size="sm" asChild>
              <Link href={`/agents/${agent.id}/conversations`}>
                All conversations <ChevronRight className="size-3.5" />
              </Link>
            </Button>
          </CardHeader>
          <div className="divide-y divide-border">
            {analytics.evaluations.length === 0 ? (
              <div className="px-5 py-6 text-center text-[11px] text-muted-foreground">
                No scored conversations in this window yet.
              </div>
            ) : null}
            {analytics.evaluations.map((conversation) => (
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
                    <Badge variant={conversation.score >= 90 ? "success" : "warning"}>
                      {conversation.score}/100
                    </Badge>
                  </div>
                  <p className="truncate text-[10px] text-muted-foreground">
                    {conversation.summary}
                  </p>
                </div>
                <span className="hidden text-[10px] text-subtle-foreground sm:block">
                  {conversation.startedAt}
                </span>
              </div>
            ))}
          </div>
        </Card>

        <div className="space-y-5">
          <Card>
            <CardHeader className="pb-3">
              <div>
                <CardTitle>Cost breakdown</CardTitle>
                <CardDescription>Where the money goes</CardDescription>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              {analytics.costBreakdown.map((item, index) => (
                <div key={item.label}>
                  <div className="mb-1 flex items-center justify-between text-[10px]">
                    <span className="text-muted-foreground">{item.label}</span>
                    <span className="font-mono">{item.value}%</span>
                  </div>
                  <div className="h-1 overflow-hidden rounded-full bg-surface-strong">
                    <div
                      className={`h-full rounded-full ${costColors[index % costColors.length]}`}
                      style={{ width: `${item.value}%` }}
                    />
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card className="bg-[var(--color-background-muted)]">
            <CardContent className="p-4">
              <div className="flex items-center gap-2 text-xs font-medium">
                <Clock3 className="size-3.5 text-[var(--color-text-accent)]" /> Latency budget
              </div>
              {analytics.latency.available ? (
                <div className="mt-2 space-y-1.5 text-[10px] text-muted-foreground">
                  <div className="flex justify-between"><span>STT finalization</span><span className="font-mono">{analytics.latency.sttMs} ms</span></div>
                  <div className="flex justify-between"><span>LLM first token</span><span className="font-mono">{analytics.latency.llmMs} ms</span></div>
                  <div className="flex justify-between"><span>TTS first chunk</span><span className="font-mono">{analytics.latency.ttsMs} ms</span></div>
                  <div className="flex justify-between border-t border-border pt-1.5 font-medium text-foreground"><span>Total</span><span className="font-mono">{analytics.latency.totalMs} ms</span></div>
                </div>
              ) : (
                <p className="mt-2 text-[10px] leading-relaxed text-muted-foreground">
                  Latency is not measured in this deployment. Stage timings are
                  recorded only when the runtime reports them for a conversation.
                </p>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </PageShell>
  );
}
