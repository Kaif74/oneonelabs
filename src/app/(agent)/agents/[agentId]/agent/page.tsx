import { notFound } from "next/navigation";
import { AgentConfig } from "@/components/agents/agent-config";
import { getAgent } from "@/lib/mock-data";

export default async function AgentConfigPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <AgentConfig agent={agent} />;
}
