import { notFound } from "next/navigation";
import { ToolsView } from "@/components/tools/tools-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentToolsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <ToolsView agentId={agent.id} />;
}
