import { notFound } from "next/navigation";
import { TestsView } from "@/components/tests/tests-view";
import { getAgent } from "@/lib/mock-data";
import {
  getAgentFromApi,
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
  const agent = (await getAgentFromApi(agentId)) ?? getAgent(agentId);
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
