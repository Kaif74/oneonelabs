import { getServerAgent } from "@/lib/oneone-api-server";
import { notFound } from "next/navigation";
import { TestsView } from "@/components/tests/tests-view";
import {
  getTestStats,
  listAgents,
  listTests,
} from "@/lib/oneone-api";

export default async function AgentTestsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  const [tests, stats, agents] = await Promise.all([
    listTests(agent.id),
    getTestStats(agent.id),
    listAgents(),
  ]);
  return (
    <TestsView
      agentId={agent.id}
      items={tests}
      stats={stats}
      agentItems={agents}
    />
  );
}
