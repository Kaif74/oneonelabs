import { notFound } from "next/navigation";
import { IssuesView } from "@/components/issues/issues-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentIssuesPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <IssuesView agentId={agent.id} />;
}
