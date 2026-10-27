import Link from "next/link";
import { notFound } from "next/navigation";
import { ArrowDownRight, ArrowUpRight, ChevronRight, Clock3, Minus, ThumbsDown, ThumbsUp } from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AnalysisToolbar } from "@/components/analysis/analysis-toolbar";
import { AreaChart, DonutChart } from "@/components/common/charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  conversations,
  getAgent,
  getAgentConversations,
  outcomeBreakdown,
  topicBreakdown,
  weeklyScores,
} from "@/lib/mock-data";
import { formatCurrency } from "@/lib/utils";

export default async function AnalysisPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  const agentConversations = getAgentConversations(agent.id);
  const totalCost = agentConversations.reduce((sum, item) => sum + item.cost, 0);
  const evaluations = conversations.slice(0, 5);

  return (
    <PageShell>
      <PageHeader
        title="Analysis"
        description="Understand outcomes, quality, cost, and the topics driving your calls."
        actions={<AnalysisToolbar />}
      />

      <div className="mb-5 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-2 xl:grid-cols-4">
        {[
          {
            label: "Resolution rate",
            value: `${agent.metrics.successRate}%`,
            delta: "+4.2%",
            positive: true,
          },
          { label: "Average turns", value: "7.4", delta: "-0.6", positive: true },
          { label: "Average CSAT", value: agent.metrics.csat || "4.7", delta: "+0.2", positive: true },
          { label: "Total cost", value: formatCurrency(totalCost || 32.4), delta: "-4.2%", positive: true },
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
            <Badge variant="success">86% resolved</Badge>
          </CardHeader>
          <CardContent>
            <DonutChart segments={outcomeBreakdown} total={128} label="calls" />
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
              { label: "Positive", value: 68, icon: ThumbsUp, tone: "text-success", bar: "bg-success" },
              { label: "Neutral", value: 24, icon: Minus, tone: "text-muted-foreground", bar: "bg-[#c9c8c2]" },
              { label: "Negative", value: 8, icon: ThumbsDown, tone: "text-danger", bar: "bg-danger" },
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
              Negative sentiment is concentrated in billing questions. Consider adding a billing
              procedure and a dedicated escalation path.
            </div>
          </CardContent>
        </Card>
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.35fr)_minmax(320px,1fr)]">
        <Card>
          <CardHeader className="pb-2">
            <div>
              <CardTitle>Evaluation trend</CardTitle>
              <CardDescription>LLM-judge score over the last 7 days</CardDescription>
            </div>
            <span className="text-lg font-semibold tracking-[-0.03em]">91.4</span>
          </CardHeader>
          <CardContent>
            <AreaChart data={weeklyScores.map((item) => item.value)} height={170} labels={false} color="#6d4aff" />
            <div className="mt-2 flex justify-between px-1 text-[10px] text-subtle-foreground">
              {weeklyScores.map((item) => (
                <span key={item.label}>{item.label}</span>
              ))}
            </div>
            <div className="mt-4 grid grid-cols-3 gap-3 border-t border-border pt-3">
              {[
                { label: "Task completion", value: "94%" },
                { label: "Tone", value: "91%" },
                { label: "Accuracy", value: "89%" },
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
            {topicBreakdown.map((topic) => (
              <div key={topic.label} className="flex items-center gap-2 text-[11px]">
                <span className="w-32 truncate text-muted-foreground">{topic.label}</span>
                <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-strong">
                  <div
                    className="h-full rounded-full bg-foreground/75"
                    style={{ width: `${(topic.count / 42) * 100}%` }}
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
            {evaluations.map((conversation) => (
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
              {[
                { label: "LLM inference", value: 41, color: "bg-foreground" },
                { label: "Speech to text", value: 24, color: "bg-[#5b8cff]" },
                { label: "Text to speech", value: 21, color: "bg-[#7cc4a4]" },
                { label: "Telephony", value: 9, color: "bg-[#f0b35b]" },
                { label: "Platform", value: 5, color: "bg-[#d9d8d3]" },
              ].map((item) => (
                <div key={item.label}>
                  <div className="mb-1 flex items-center justify-between text-[10px]">
                    <span className="text-muted-foreground">{item.label}</span>
                    <span className="font-mono">{item.value}%</span>
                  </div>
                  <div className="h-1 overflow-hidden rounded-full bg-surface-strong">
                    <div className={`h-full rounded-full ${item.color}`} style={{ width: `${item.value}%` }} />
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card className="bg-[linear-gradient(145deg,#fcfbf7,#f7f4ff)]">
            <CardContent className="p-4">
              <div className="flex items-center gap-2 text-xs font-medium">
                <Clock3 className="size-3.5 text-[#6d4aff]" /> Latency budget
              </div>
              <div className="mt-2 space-y-1.5 text-[10px] text-muted-foreground">
                <div className="flex justify-between"><span>STT finalization</span><span className="font-mono">180 ms</span></div>
                <div className="flex justify-between"><span>LLM first token</span><span className="font-mono">410 ms</span></div>
                <div className="flex justify-between"><span>TTS first chunk</span><span className="font-mono">90 ms</span></div>
                <div className="flex justify-between border-t border-border pt-1.5 font-medium text-foreground"><span>Total</span><span className="font-mono">680 ms</span></div>
              </div>
            </CardContent>
          </Card>
        </div>
      </div>
    </PageShell>
  );
}
