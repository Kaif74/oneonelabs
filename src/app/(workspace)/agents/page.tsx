import Link from "next/link";
import { ArrowUpRight, Clock3 } from "lucide-react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { AgentAvatar } from "@/components/common/agent-avatar";
import { AgentStatusBadge } from "@/components/common/status-badge";
import {
  CreateAgentButton,
  CreateAgentTemplateButton,
} from "@/components/agents/create-agent-dialog";
import { listAgents } from "@/lib/oneone-api";

const templates = [
  {
    template: "booking",
    name: "Booking & reservations",
    description: "Check availability, collect details, and confirm bookings.",
    icon: "📅",
    tone: "bg-[var(--color-warning-muted)]",
  },
  {
    template: "support",
    name: "Customer support",
    description: "Resolve common issues with knowledge-grounded answers.",
    icon: "💬",
    tone: "bg-[var(--color-info-muted)]",
  },
  {
    template: "sales",
    name: "Lead qualification",
    description: "Qualify inbound leads and book demos on outbound calls.",
    icon: "🎯",
    tone: "bg-[var(--color-accent-muted)]",
  },
];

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

      <Grid columns={{ minWidth: 160, max: 4 }} gap={3} className="mb-6">
        {[
          { label: "Total agents", value: agents.length },
          { label: "Live", value: live, dot: true },
          { label: "Drafts", value: drafts },
          { label: "Conversations", value: totalConversations },
        ].map((stat) => (
          <Card key={stat.label} padding={4}>
            <HStack gap={1.5} align="center">
              {stat.dot ? <span className="size-1.5 rounded-full bg-success" /> : null}
              <Text type="supporting">{stat.label}</Text>
            </HStack>
            <Text type="body" size="xl" weight="semibold" className="mt-1 block">
              {stat.value.toLocaleString()}
            </Text>
          </Card>
        ))}
      </Grid>

      <Grid columns={{ minWidth: 420, max: 2 }} gap={4}>
        {agents.map((agent) => (
          <Card key={agent.id} padding={0} className="group overflow-hidden">
            <HStack gap={3} align="start" padding={4}>
              <AgentAvatar
                initials={agent.initials}
                color={agent.color}
                size="lg"
                status={agent.status}
              />
              <div className="min-w-0 flex-1">
                <Link
                  href={`/agents/${agent.id}`}
                  className="text-[13px] font-semibold tracking-[-0.01em] hover:underline"
                >
                  {agent.name}
                </Link>
                <HStack gap={1.5} align="center" className="mt-1 flex-wrap">
                  <AgentStatusBadge status={agent.status} />
                  {agent.tags.slice(0, 2).map((tag) => (
                    <Badge key={tag} variant="neutral" label={tag} />
                  ))}
                </HStack>
                <Text type="supporting" maxLines={2} className="mt-2 block">
                  {agent.description}
                </Text>
                <HStack gap={4} align="center" className="mt-3 flex-wrap">
                  <Text type="supporting">
                    Voice{" "}
                    <span className="font-medium text-foreground">{agent.voiceName}</span>
                  </Text>
                  <Text type="supporting">
                    LLM{" "}
                    <span className="font-medium text-foreground">{agent.llmModel}</span>
                  </Text>
                  <Text type="supporting">
                    Lang{" "}
                    <span className="font-medium text-foreground">{agent.language}</span>
                  </Text>
                </HStack>
              </div>
            </HStack>
            <Grid columns={4} gap={0} className="border-t border-border bg-surface-subtle">
              {[
                {
                  label: "Conversations",
                  value: agent.metrics.conversations.toLocaleString(),
                },
                { label: "Success", value: `${agent.metrics.successRate}%` },
                { label: "Avg. cost", value: `$${agent.metrics.avgCost.toFixed(2)}` },
                { label: "CSAT", value: agent.metrics.csat || "—" },
              ].map((metric) => (
                <div
                  key={metric.label}
                  className="border-r border-border px-3 py-2.5 last:border-0"
                >
                  <Text type="supporting">{metric.label}</Text>
                  <Text type="code" className="mt-0.5 block">
                    {metric.value}
                  </Text>
                </div>
              ))}
            </Grid>
            <HStack
              justify="between"
              align="center"
              className="border-t border-border px-4 py-2.5"
            >
              <HStack gap={1.5} align="center">
                <Clock3 className="size-3 text-subtle-foreground" />
                <Text type="supporting">Updated {agent.updatedAt}</Text>
              </HStack>
              <HStack gap={1.5} align="center">
                <Button
                  label="Configure"
                  variant="ghost"
                  size="sm"
                  href={`/agents/${agent.id}/agent`}
                />
                <Button
                  label="Open"
                  variant="secondary"
                  size="sm"
                  icon={<ArrowUpRight className="size-3" />}
                  href={`/agents/${agent.id}`}
                />
              </HStack>
            </HStack>
          </Card>
        ))}
      </Grid>

      <VStack gap={0.5} className="mt-8">
        <HStack justify="between" align="end">
          <VStack gap={0.5}>
            <Heading level={2}>Start from a template</Heading>
            <Text type="supporting">
              Pre-built prompts, tools, and test cases for common jobs.
            </Text>
          </VStack>
          <Text type="supporting">{templates.length} templates</Text>
        </HStack>
      </VStack>
      <Grid columns={{ minWidth: 240, max: 3 }} gap={3} className="mt-3">
        {templates.map((template) => (
          <CreateAgentTemplateButton
            key={template.name}
            template={template.template}
            name={template.name}
            description={template.description}
            icon={template.icon}
            tone={template.tone}
          />
        ))}
      </Grid>
    </PageShell>
  );
}
