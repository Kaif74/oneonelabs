import { notFound } from "next/navigation";
import { AgentArchitect } from "@/components/architect/agent-architect";
import { getAgent } from "@/lib/mock-data";

export default async function AgentArchitectPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <AgentArchitect agent={agent} />;
}
