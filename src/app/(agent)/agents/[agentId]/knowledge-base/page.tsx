import { getServerAgent } from "@/lib/oneone-api-server";
import { notFound } from "next/navigation";
import { KnowledgeBaseView } from "@/components/knowledge/knowledge-base-view";
import { listKnowledgeDocuments } from "@/lib/oneone-api";

export default async function AgentKnowledgeBasePage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [agent, documents] = await Promise.all([getServerAgent(agentId), listKnowledgeDocuments(agentId)]);
  if (!agent) notFound();
  return <KnowledgeBaseView agentId={agent.id} items={documents} />;
}
