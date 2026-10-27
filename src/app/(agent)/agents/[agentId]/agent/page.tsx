import { notFound } from "next/navigation";
import { AgentConfig } from "@/components/agents/agent-config";
import { getAgent } from "@/lib/mock-data";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentConfigPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = (await getAgentFromApi(agentId)) ?? getAgent(agentId);
  if (!agent) notFound();
  return <AgentConfig agent={agent} />;
}
