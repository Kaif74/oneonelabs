import { notFound } from "next/navigation";
import { ConversationsView } from "@/components/conversations/conversations-view";
import { getAgent } from "@/lib/mock-data";
import { getAgentFromApi, listConversations } from "@/lib/oneone-api";

export default async function AgentConversationsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = (await getAgentFromApi(agentId)) ?? getAgent(agentId);
  if (!agent) notFound();
  const conversations = await listConversations(agent.id);
  return <ConversationsView items={conversations} agentId={agent.id} />;
}
