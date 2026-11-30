import { notFound } from "next/navigation";
import { UsersView } from "@/components/users/users-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentUsersPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <UsersView />;
}
