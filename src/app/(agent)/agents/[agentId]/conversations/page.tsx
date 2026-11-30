import { getServerAgent } from "@/lib/oneone-api-server";
import { notFound } from "next/navigation";
import { ConversationsView } from "@/components/conversations/conversations-view";
import { listConversations } from "@/lib/oneone-api";

export default async function AgentConversationsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [agent, conversations] = await Promise.all([getServerAgent(agentId), listConversations(agentId)]);
  if (!agent) notFound();
  return <ConversationsView items={conversations} agentId={agent.id} />;
}
