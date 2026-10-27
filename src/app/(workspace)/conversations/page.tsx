import { ConversationsView } from "@/components/conversations/conversations-view";
import { listConversations } from "@/lib/oneone-api";

export default async function ConversationsPage() {
  const conversations = await listConversations();
  return <ConversationsView items={conversations} />;
}
