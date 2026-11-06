import { notFound } from "next/navigation";
import { UsersView } from "@/components/users/users-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentUsersPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <UsersView />;
}
