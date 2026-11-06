import { notFound } from "next/navigation";
import { VersionsView } from "@/components/versions/versions-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentVersionsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <VersionsView agentId={agent.id} agentName={agent.name} />;
}
