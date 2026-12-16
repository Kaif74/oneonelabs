import { ConversationsView } from "@/components/conversations/conversations-view";
import {
  listConversationsPage,
  parseConversationListFilters,
  type ConversationSearchParams,
} from "@/lib/oneone-api";

export default async function ConversationsPage({
  searchParams,
}: {
  searchParams: Promise<ConversationSearchParams>;
}) {
  const filters = parseConversationListFilters(await searchParams);
  const page = await listConversationsPage(filters);
  return <ConversationsView page={page} filters={filters} />;
}
