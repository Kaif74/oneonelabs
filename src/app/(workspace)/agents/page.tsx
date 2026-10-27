import Link from "next/link";
import { ArrowUpRight, Clock3, MoreHorizontal, Plus, Sparkles } from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { AgentStatusBadge } from "@/components/common/status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CreateAgentButton } from "@/components/agents/create-agent-dialog";
import { listAgents } from "@/lib/oneone-api";

const templateCount = 6;

export default async function AgentsPage() {
  const agents = await listAgents();
  const live = agents.filter((agent) => agent.status === "active").length;
  const drafts = agents.filter((agent) => agent.status === "draft").length;
  const totalConversations = agents.reduce(
    (sum, agent) => sum + agent.metrics.conversations,
    0
  );

  return (
    <PageShell>
      <PageHeader
        title="Agents"
        description="Build, version, and deploy voice agents from one workspace."
        actions={<CreateAgentButton />}
      />

      <div className="mb-6 grid gap-px overflow-hidden rounded-xl border border-border bg-border sm:grid-cols-4">
        {[
          { label: "Total agents", value: agents.length },
          { label: "Live", value: live, dot: true },
          { label: "Drafts", value: drafts },
          { label: "Conversations", value: totalConversations },
        ].map((stat) => (
          <div key={stat.label} className="bg-surface px-4 py-3.5">
            <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              {stat.dot ? <span className="size-1.5 rounded-full bg-success" /> : null}
              {stat.label}
            </div>
            <div className="mt-1 text-xl font-semibold tracking-[-0.03em]">
              {stat.value.toLocaleString()}
            </div>
          </div>
        ))}
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        {agents.map((agent) => (
          <Card key={agent.id} className="group overflow-hidden transition hover:border-border-strong">
            <div className="flex items-start gap-3.5 p-4">
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="lg"
                status={agent.status}
              />
              <div className="min-w-0 flex-1">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <Link
                      href={`/agents/${agent.id}`}
                      className="text-[13px] font-semibold tracking-[-0.01em] hover:underline"
                    >
                      {agent.name}
                    </Link>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5">
                      <AgentStatusBadge status={agent.status} />
                      {agent.tags.slice(0, 2).map((tag) => (
                        <Badge key={tag} variant="outline">
                          {tag}
                        </Badge>
                      ))}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="grid size-7 shrink-0 place-items-center rounded-md text-muted-foreground hover:bg-surface-strong hover:text-foreground"
                    aria-label="Agent actions"
                  >
                    <MoreHorizontal className="size-4" />
                  </button>
                </div>
                <p className="mt-2 line-clamp-2 text-[11px] leading-relaxed text-muted-foreground">
                  {agent.description}
                </p>
                <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-[10px] text-subtle-foreground">
                  <span>
                    Voice <span className="font-medium text-foreground">{agent.voiceName}</span>
                  </span>
                  <span>
                    LLM <span className="font-medium text-foreground">{agent.llmModel}</span>
                  </span>
                  <span>
                    Lang <span className="font-medium text-foreground">{agent.language}</span>
                  </span>
                </div>
              </div>
            </div>
            <div className="grid grid-cols-4 border-t border-border bg-surface-subtle/55">
              {[
                { label: "Conversations", value: agent.metrics.conversations.toLocaleString() },
                { label: "Success", value: `${agent.metrics.successRate}%` },
                { label: "Avg. cost", value: `$${agent.metrics.avgCost.toFixed(2)}` },
                { label: "CSAT", value: agent.metrics.csat || "-" },
              ].map((metric) => (
                <div key={metric.label} className="border-r border-border px-3 py-2.5 last:border-0">
                  <div className="text-[9px] uppercase tracking-[0.06em] text-subtle-foreground">
                    {metric.label}
                  </div>
                  <div className="mt-0.5 font-mono text-[11px] text-foreground">{metric.value}</div>
                </div>
              ))}
            </div>
            <div className="flex items-center justify-between border-t border-border px-4 py-2.5">
              <span className="flex items-center gap-1.5 text-[10px] text-subtle-foreground">
                <Clock3 className="size-3" /> Updated {agent.updatedAt}
              </span>
              <div className="flex items-center gap-1.5">
                <Button variant="ghost" size="xs" asChild>
                  <Link href={`/agents/${agent.id}/agent`}>Configure</Link>
                </Button>
                <Button variant="secondary" size="xs" asChild>
                  <Link href={`/agents/${agent.id}`}>
                    Open <ArrowUpRight className="size-3" />
                  </Link>
                </Button>
              </div>
            </div>
          </Card>
        ))}
      </div>

      <div className="mt-8">
        <div className="mb-3 flex items-end justify-between">
          <div>
            <h2 className="text-[13px] font-semibold">Start from a template</h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Pre-built prompts, tools, and test cases for common jobs.
            </p>
          </div>
          <span className="text-[11px] text-subtle-foreground">{templateCount} templates</span>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {[
            {
              name: "Booking & reservations",
              description: "Check availability, collect details, and confirm bookings.",
              icon: "🏨",
              tone: "bg-[#fdf6e9]",
            },
            {
              name: "Customer support",
              description: "Resolve common issues with knowledge-grounded answers.",
              icon: "🎧",
              tone: "bg-[#eef3ff]",
            },
            {
              name: "Lead qualification",
              description: "Qualify inbound leads and book demos on outbound calls.",
              icon: "📈",
              tone: "bg-[#f4eeff]",
            },
          ].map((template) => (
            <button
              key={template.name}
              type="button"
              className="group flex items-start gap-3 rounded-xl border border-border bg-surface p-4 text-left transition hover:border-border-strong hover:shadow-[0_8px_24px_-18px_rgba(20,20,19,0.3)]"
            >
              <span className={`grid size-9 shrink-0 place-items-center rounded-lg text-base ${template.tone}`}>
                {template.icon}
              </span>
              <span className="min-w-0 flex-1">
                <span className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold">{template.name}</span>
                  <Plus className="size-3.5 text-subtle-foreground transition group-hover:text-foreground" />
                </span>
                <span className="mt-1 block text-[11px] leading-relaxed text-muted-foreground">
                  {template.description}
                </span>
              </span>
            </button>
          ))}
        </div>
      </div>

      <div className="mt-6 flex items-center justify-between rounded-xl border border-dashed border-border-strong bg-surface-subtle/50 px-4 py-3">
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <Sparkles className="size-3.5 text-[#6d4aff]" />
          Want a custom agent? Describe it to Architect and review the generated config.
        </div>
        <Button variant="architect" size="sm" asChild>
          <Link href="/architect">Open Architect</Link>
        </Button>
      </div>
    </PageShell>
  );
}
