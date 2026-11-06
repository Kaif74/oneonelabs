import { notFound } from "next/navigation";
import { AgentConfig } from "@/components/agents/agent-config";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentConfigPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <AgentConfig agent={agent} />;
}
