import { notFound } from "next/navigation";
import { IssuesView } from "@/components/issues/issues-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentIssuesPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <IssuesView agentId={agent.id} />;
}
