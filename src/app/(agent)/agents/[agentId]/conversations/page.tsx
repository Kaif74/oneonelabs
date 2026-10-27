import { notFound } from "next/navigation";
import { ConversationsView } from "@/components/conversations/conversations-view";
import { getAgent, getAgentConversations } from "@/lib/mock-data";

export default async function AgentConversationsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <ConversationsView items={getAgentConversations(agent.id)} agentId={agent.id} />;
}
