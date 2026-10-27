import { notFound } from "next/navigation";
import { TestsView } from "@/components/tests/tests-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentTestsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <TestsView agentId={agent.id} />;
}
