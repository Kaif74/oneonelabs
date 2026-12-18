import { getServerAgent } from "@/lib/oneone-api-server";
import { notFound } from "next/navigation";
import { ConversationsView } from "@/components/conversations/conversations-view";
import {
  listConversationInboxPage,
  parseConversationListFilters,
  type ConversationSearchParams,
} from "@/lib/oneone-api";

export default async function AgentConversationsPage({
  params,
  searchParams,
}: {
  params: Promise<{ agentId: string }>;
  searchParams: Promise<ConversationSearchParams>;
}) {
  const [{ agentId }, query] = await Promise.all([params, searchParams]);
  const filters = parseConversationListFilters(query);
  const [agent, page] = await Promise.all([
    getServerAgent(agentId),
    listConversationInboxPage(filters, agentId),
  ]);
  if (!agent) notFound();
  return <ConversationsView page={page} filters={filters} agentId={agent.id} />;
}
