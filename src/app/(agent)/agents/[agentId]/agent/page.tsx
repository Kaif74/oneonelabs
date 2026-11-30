import { notFound } from "next/navigation";
import { AgentConfig } from "@/components/agents/agent-config";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentConfigPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <AgentConfig agent={agent} />;
}
