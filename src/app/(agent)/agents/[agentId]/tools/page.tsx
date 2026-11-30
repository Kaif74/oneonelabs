import { getServerAgent } from "@/lib/oneone-api-server";
import { notFound } from "next/navigation";
import { ToolsView } from "@/components/tools/tools-view";
import { listTools } from "@/lib/oneone-api";

export default async function AgentToolsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [agent, tools] = await Promise.all([getServerAgent(agentId), listTools(agentId)]);
  if (!agent) notFound();
  return <ToolsView agentId={agent.id} items={tools} />;
}
