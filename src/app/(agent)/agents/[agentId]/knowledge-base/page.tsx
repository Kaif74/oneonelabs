import { notFound } from "next/navigation";
import { KnowledgeBaseView } from "@/components/knowledge/knowledge-base-view";
import { getAgentFromApi, listKnowledgeDocuments } from "@/lib/oneone-api";

export default async function AgentKnowledgeBasePage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  const documents = await listKnowledgeDocuments(agent.id);
  return <KnowledgeBaseView agentId={agent.id} items={documents} />;
}
