import { notFound } from "next/navigation";
import { ToolsView } from "@/components/tools/tools-view";
import { getAgentFromApi, listTools } from "@/lib/oneone-api";

export default async function AgentToolsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  const tools = await listTools(agent.id);
  return <ToolsView agentId={agent.id} items={tools} />;
}
