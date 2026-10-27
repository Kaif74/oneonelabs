import { notFound } from "next/navigation";
import { VersionsView } from "@/components/versions/versions-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentVersionsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <VersionsView agentId={agent.id} agentName={agent.name} />;
}
