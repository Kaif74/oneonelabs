import { notFound } from "next/navigation";
import { UsersView } from "@/components/users/users-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentUsersPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <UsersView />;
}
