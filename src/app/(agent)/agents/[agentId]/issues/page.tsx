import { notFound } from "next/navigation";
import { IssuesView } from "@/components/issues/issues-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentIssuesPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <IssuesView agentId={agent.id} />;
}
