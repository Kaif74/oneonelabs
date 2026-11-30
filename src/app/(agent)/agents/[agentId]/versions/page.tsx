import { notFound } from "next/navigation";
import { VersionsView } from "@/components/versions/versions-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentVersionsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <VersionsView agentId={agent.id} agentName={agent.name} />;
}
