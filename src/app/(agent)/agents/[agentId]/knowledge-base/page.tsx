import { KnowledgeBaseView } from "@/components/knowledge/knowledge-base-view";
import { getAgent } from "@/lib/mock-data";
import { notFound } from "next/navigation";

export default async function AgentKnowledgeBasePage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <KnowledgeBaseView agentId={agent.id} />;
}
