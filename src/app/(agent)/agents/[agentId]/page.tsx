import Link from "next/link";
import { cache, Suspense } from "react";
import { notFound } from "next/navigation";
import {
  ArrowUpRight,
  AudioLines,
  BookOpen,
  Check,
  ChevronRight,
  Circle,
  FlaskConical,
  LayoutDashboard,
  Phone,
  Settings2,
  Sparkles,
  Wrench,
} from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { AgentStatusBadge } from "@/components/common/status-badge";
import { ChannelBadge } from "@/components/common/channel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import {
  StartConversationButton,
  StartConversationRow,
} from "@/components/agents/spotlight-quick-actions";
import {
  listRecentConversations,
  listKnowledgeDocuments,
  listPhoneNumbers,
  listTests,
  listTools,
} from "@/lib/oneone-api";
import { getServerAgent } from "@/lib/oneone-api-server";
import type { Agent } from "@/lib/types";
import { Skeleton } from "@/components/ui/skeleton";
import { formatCurrency, formatDuration } from "@/lib/utils";

const waveform = [34, 62, 46, 88, 58, 100, 72, 47, 82, 54, 68, 38, 74, 52, 90, 44, 66, 36];

export default async function SpotlightPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();

  return (
    <PageShell>
      <PageHeader
        title="Spotlight"
        description="Monitor your agent and pick up where you left off."
        actions={
          <>
            <Button variant="secondary" size="icon-sm" asChild>
              <Link href={`/agents/${agent.id}/settings`} aria-label="Agent settings">
                <Settings2 className="size-4" />
              </Link>
            </Button>
            <Button variant="secondary" size="sm" asChild>
              <Link href={`/agents/${agent.id}/dashboards`}>
                <LayoutDashboard className="size-3.5" /> View dashboards
              </Link>
            </Button>
          </>
        }
      />

      <div className="overflow-hidden rounded-2xl border border-border bg-[linear-gradient(135deg,#f8f6ef_0%,#fbfaf7_48%,#f4f3ed_100%)]">
        <div className="relative px-5 py-6 sm:px-8 sm:py-8 lg:px-10">
          <div className="dot-grid pointer-events-none absolute inset-0 opacity-[0.35]" />
          <div className="relative grid items-center gap-8 lg:grid-cols-[1.15fr_0.85fr]">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <AgentStatusBadge status={agent.status} />
                <Badge variant="outline">{agent.language}</Badge>
              </div>
              <h2 className="mt-4 text-[26px] font-semibold leading-8 tracking-[-0.04em] sm:text-[30px]">
                {agent.name}
              </h2>
              <p className="mt-1.5 max-w-lg text-[13px] leading-relaxed text-muted-foreground">
                {agent.description || "Start a conversation or jump straight into configuration."}
              </p>

              <div className="mt-5 flex items-center gap-2">
                <StartConversationButton />
                <Button variant="secondary" size="md" asChild>
                  <Link href={`/agents/${agent.id}/agent`}>Configure agent</Link>
                </Button>
              </div>

              <div className="mt-5 grid max-w-xl gap-0.5 rounded-xl border border-border/80 bg-surface/55 p-1.5 backdrop-blur-sm sm:grid-cols-2">
                <StartConversationRow />
                <Link
                  href={`/agents/${agent.id}/agent`}
                  className="group flex items-center gap-3 rounded-lg border border-transparent px-2 py-2 text-left transition hover:border-border hover:bg-surface"
                >
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-border bg-surface">
                    <Settings2 className="size-4" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-xs font-medium">Configure agent</span>
                    <span className="block text-[10px] text-muted-foreground">
                      Prompt, voice, and behavior
                    </span>
                  </span>
                  <ChevronRight className="size-4 text-subtle-foreground transition group-hover:translate-x-0.5 group-hover:text-foreground" />
                </Link>
                <Link
                  href="/developers#agents"
                  className="group flex items-center gap-3 rounded-lg border border-transparent px-2 py-2 text-left transition hover:border-border hover:bg-surface sm:col-span-2"
                >
                  <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-border bg-surface">
                    <BookOpen className="size-4" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-xs font-medium">OneOne agent guide</span>
                    <span className="block text-[10px] text-muted-foreground">
                      Configure, test, and publish your agent
                    </span>
                  </span>
                  <ChevronRight className="size-3.5 text-subtle-foreground transition group-hover:text-foreground" />
                </Link>
              </div>
            </div>

            <div className="relative hidden lg:block">
              <div className="relative mx-auto flex size-[310px] items-center justify-center">
                <div className="absolute inset-0 rounded-full border border-[#e7e3d8]" />
                <div className="absolute inset-8 rounded-full border border-[#e9e5db]" />
                <div className="absolute inset-16 rounded-full border border-[#ede9e0]" />
                <div className="absolute inset-0 rounded-full bg-[radial-gradient(circle_at_50%_40%,rgba(255,255,255,0.85),transparent_62%)]" />
                <div className="absolute inset-20 rounded-full bg-surface shadow-[0_22px_60px_-20px_rgba(20,20,19,0.28)] ring-1 ring-black/[0.04]" />
                <div className="relative flex flex-col items-center">
                  <AgentAvatar
                    initials={agent.initials}
                    color={agent.color}
                    size="xl"
                    status={agent.status}
                  />
                  <div className="mt-3 flex h-7 items-center gap-[3px]">
                    {waveform.map((height, index) => (
                      <span
                        key={index}
                        className="w-[2.5px] animate-wave rounded-full bg-foreground/35"
                        style={{
                          height: `${height}%`,
                          animationDelay: `${index * 70}ms`,
                          animationDuration: `${1100 + (index % 4) * 140}ms`,
                        }}
                      />
                    ))}
                  </div>
                </div>
              </div>
              <div className="absolute -bottom-1 left-1/2 w-[270px] -translate-x-1/2 rounded-xl border border-border bg-surface/90 p-3 shadow-[0_12px_32px_-18px_rgba(20,20,19,0.3)] backdrop-blur">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className="grid size-7 place-items-center rounded-lg bg-[#f4f1e8]">
                      <AudioLines className="size-3.5 text-[#7d641d]" />
                    </span>
                    <div>
                      <div className="text-[10px] font-medium">{agent.voiceName}</div>
                      <div className="text-[9px] text-subtle-foreground">
                        {agent.llmProvider} · {agent.llmModel}
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
        <div className="grid border-t border-border bg-surface/55 backdrop-blur-sm sm:grid-cols-2 lg:grid-cols-4">
          {[
            {
              label: "Conversations",
              value: agent.metrics.conversations.toLocaleString(),
              detail: "All time",
            },
            {
              label: "Success rate",
              value: `${agent.metrics.successRate}%`,
              detail: "Resolved conversations",
            },
            {
              label: "Avg. duration",
              value: formatDuration(agent.metrics.avgDurationSec),
              detail: "Across all channels",
            },
            {
              label: "Avg. cost",
              value: formatCurrency(agent.metrics.avgCost),
              detail: "Voice + LLM",
            },
          ].map((stat) => (
            <div
              key={stat.label}
              className="border-b border-border px-5 py-3 last:border-0 sm:border-r sm:last:border-r-0 lg:border-b-0"
            >
              <div className="text-[10px] uppercase tracking-[0.06em] text-subtle-foreground">
                {stat.label}
              </div>
              <div className="mt-0.5 flex items-baseline gap-2">
                <span className="text-lg font-semibold tracking-[-0.03em]">{stat.value}</span>
                <span className="text-[10px] text-subtle-foreground">{stat.detail}</span>
              </div>
            </div>
          ))}
        </div>
      </div>
      <div className="mt-5 grid gap-5 xl:grid-cols-[minmax(0,1.7fr)_minmax(320px,1fr)]">
        <Suspense fallback={<Skeleton className="h-64 w-full max-w-full" />}>
          <RecentConversations agentId={agentId} />
        </Suspense>
        <Suspense fallback={<Skeleton className="h-64 w-full max-w-full" />}>
          <SetupCard agent={agent} />
        </Suspense>
      </div>
      <Suspense fallback={<Skeleton className="mt-6 h-24 w-full max-w-full" />}>
        <ModuleLinks agentId={agentId} />
      </Suspense>
      <div className="mt-6 flex items-center justify-between rounded-xl border border-border bg-[linear-gradient(110deg,#fcfbf7,#f7f4ff)] px-4 py-3">
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <Sparkles className="size-3.5 text-[#6d4aff]" />
          Need to change how this agent behaves? Update its prompt, voice, and tools.
        </div>
        <Button variant="secondary" size="sm" asChild>
          <Link href={`/agents/${agent.id}/agent`}>Configure agent</Link>
        </Button>
      </div>
    </PageShell>
  );
}

const loadAgentResources = cache((agentId: string) =>
  Promise.all([
    listTests(agentId),
    listKnowledgeDocuments(agentId),
    listTools(agentId),
  ]),
);

async function RecentConversations({ agentId }: { agentId: string }) {
  const recent = await listRecentConversations(4, agentId);
  return (
    <Card className="min-w-0">
      <CardHeader className="pb-2">
        <div>
          <CardTitle>Recent conversations</CardTitle>
          <CardDescription>Live calls and web sessions with this agent</CardDescription>
        </div>
        <Button variant="secondary" size="sm" asChild>
          <Link href={`/agents/${agentId}/conversations`}>
            View all <ChevronRight className="size-3.5" />
          </Link>
        </Button>
      </CardHeader>
      <div className="divide-y divide-border">
        {recent.map((conversation) => (
          <Link
            key={conversation.id}
            href={`/agents/${agentId}/conversations`}
            className="group flex items-center gap-3 px-5 py-3 transition hover:bg-surface-subtle/60"
          >
            <span className="grid size-8 shrink-0 place-items-center rounded-full bg-surface-strong text-[10px] font-semibold text-muted-foreground">
              {conversation.userName
                .split(" ")
                .map((part) => part[0])
                .join("")}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-xs font-medium group-hover:underline">
                  {conversation.userName}
                </span>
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
              <p className="mt-0.5 truncate text-[10px] text-muted-foreground">
                {conversation.summary}
              </p>
            </div>
            <div className="hidden items-center gap-5 sm:flex">
              <ChannelBadge channel={conversation.channel} />
              <span className="w-14 text-right font-mono text-[10px] text-muted-foreground">
                {formatDuration(conversation.durationSec)}
              </span>
              <span className="w-20 text-right text-[10px] text-subtle-foreground">
                {conversation.startedAt}
              </span>
            </div>
            <ChevronRight className="size-3.5 shrink-0 text-subtle-foreground" />
          </Link>
        ))}
        {recent.length === 0 ? (
          <div className="px-5 py-10 text-center text-xs text-muted-foreground">
            No conversations yet. Start a conversation to generate your first one.
          </div>
        ) : null}
      </div>
    </Card>
  );
}

async function SetupCard({ agent }: { agent: Agent }) {
  const [agentTests, knowledge, tools] = await loadAgentResources(agent.id);
  const testsPassing = agentTests.filter((test) => test.status === "passed").length;
  const setupItems = [
    {
      key: "voice",
      label: "Choose a voice",
      detail: agent.voiceName || agent.voiceId,
    },
    {
      key: "prompt",
      label: "Write the prompt",
      detail: "System prompt and first message",
    },
    {
      key: "knowledge",
      label: "Add knowledge",
      detail:
        knowledge.length > 0
          ? `${knowledge.length} source${knowledge.length === 1 ? "" : "s"} indexed`
          : "No sources indexed",
    },
    {
      key: "tools",
      label: "Connect tools",
      detail:
        tools.length > 0
          ? `${tools.length} tool${tools.length === 1 ? "" : "s"} configured`
          : "No tools configured",
    },
    {
      key: "test",
      label: "Run a test",
      detail:
        agentTests.length > 0
          ? `${testsPassing}/${agentTests.length} passing`
          : "No tests created",
    },
  ] as const;

  const completedSetup = setupItems.filter(
    (item) => agent.setup[item.key as keyof typeof agent.setup]
  );
  const progress = Math.round((completedSetup.length / setupItems.length) * 100);

  return (
    <Card className="min-w-0">
      <CardHeader className="pb-2">
        <div>
          <CardTitle>Setup</CardTitle>
          <CardDescription>Everything needed for production</CardDescription>
        </div>
        <span className="font-mono text-[11px] text-muted-foreground">{progress}%</span>
      </CardHeader>
      <CardContent className="pt-1">
        <div className="mb-3 h-1 overflow-hidden rounded-full bg-surface-strong">
          <div
            className="h-full rounded-full bg-foreground"
            style={{ width: `${progress}%` }}
          />
        </div>
        <div className="space-y-1">
          {setupItems.map((item) => {
            const done = agent.setup[item.key as keyof typeof agent.setup];
            return (
              <div key={item.key} className="flex items-start gap-2.5 py-1.5">
                {done ? (
                  <span className="mt-0.5 grid size-4 place-items-center rounded-full bg-foreground text-white">
                    <Check className="size-2.5" />
                  </span>
                ) : (
                  <Circle className="mt-0.5 size-4 text-border-strong" />
                )}
                <div className="min-w-0 flex-1">
                  <div
                    className={
                      done
                        ? "text-[11px] font-medium text-foreground"
                        : "text-[11px] font-medium text-muted-foreground"
                    }
                  >
                    {item.label}
                  </div>
                  <div className="text-[10px] text-subtle-foreground">{item.detail}</div>
                </div>
                {done ? null : (
                  <Link
                    href={`/agents/${agent.id}/agent`}
                    className="text-[10px] font-medium text-foreground hover:underline"
                  >
                    Fix
                  </Link>
                )}
              </div>
            );
          })}
        </div>
        <Button variant="secondary" size="sm" asChild className="mt-3 w-full">
          <Link href={`/agents/${agent.id}/agent`}>
            Review configuration <ChevronRight className="size-3.5" />
          </Link>
        </Button>
      </CardContent>
    </Card>
  );
}

async function ModuleLinks({ agentId }: { agentId: string }) {
  const [[agentTests, knowledge, tools], attachedNumbers] = await Promise.all([
    loadAgentResources(agentId),
    listPhoneNumbers(agentId),
  ]);
  const testsPassing = agentTests.filter((test) => test.status === "passed").length;
  const attachedProviders = [...new Set(attachedNumbers.map((number) => number.provider))];
  return (
    <div className="mt-6 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {[
        {
          label: "Knowledge Base",
          value: `${knowledge.length} sources`,
          detail:
            knowledge.reduce((total, document) => total + document.chunks, 0) > 0
              ? `${knowledge.reduce((total, document) => total + document.chunks, 0)} indexed chunks`
              : "No chunks indexed",
          href: `/agents/${agentId}/knowledge-base`,
          icon: BookOpen,
          tone: "bg-[#eef3ff] text-[#2d5bb8]",
        },
        {
          label: "Tools",
          value: `${tools.length} configured`,
          detail:
            tools.length > 0
              ? `${tools.filter((tool) => tool.status === "ready").length} ready`
              : "No tools configured",
          href: `/agents/${agentId}/tools`,
          icon: Wrench,
          tone: "bg-[#fdf6e9] text-[#8a6114]",
        },
        {
          label: "Tests",
          value: `${testsPassing}/${agentTests.length} passing`,
          detail: agentTests.length > 0 ? "Across configured tests" : "No tests created",
          href: `/agents/${agentId}/tests`,
          icon: FlaskConical,
          tone: "bg-[#eef7ef] text-[#237a43]",
        },
        {
          label: "Phone Numbers",
          value: `${attachedNumbers.length} attached`,
          detail: attachedProviders.length
            ? attachedProviders.join(" + ")
            : "Attach a number in Telephony",
          href: `/agents/${agentId}/settings`,
          icon: Phone,
          tone: "bg-[#f4eeff] text-[#6d3fc0]",
        },
      ].map((module) => {
        const Icon = module.icon;
        return (
          <Link
            key={module.label}
            href={module.href}
            className="group flex items-start gap-3 rounded-xl border border-border bg-surface p-4 transition hover:border-border-strong hover:shadow-[0_8px_24px_-18px_rgba(20,20,19,0.3)]"
          >
            <span className={`grid size-8 shrink-0 place-items-center rounded-lg ${module.tone}`}>
              <Icon className="size-4" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="flex items-center justify-between gap-1">
                <span className="text-xs font-medium">{module.label}</span>
                <ArrowUpRight className="size-3.5 text-subtle-foreground opacity-0 transition group-hover:opacity-100" />
              </span>
              <span className="mt-0.5 block text-[11px] font-medium text-foreground">
                {module.value}
              </span>
              <span className="block text-[10px] text-subtle-foreground">{module.detail}</span>
            </span>
          </Link>
        );
      })}
    </div>
  );
}
