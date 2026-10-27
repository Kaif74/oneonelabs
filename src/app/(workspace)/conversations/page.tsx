import { ConversationsView } from "@/components/conversations/conversations-view";
import { conversations } from "@/lib/mock-data";

export default function ConversationsPage() {
  return <ConversationsView items={conversations} />;
}
