import { notFound } from "next/navigation";
import { UsersView } from "@/components/users/users-view";
import { canEditWorkspaceContent } from "@/lib/auth-types";
import { getServerAgent, requireServerAuthSession } from "@/lib/oneone-api-server";

export default async function AgentUsersPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [agent, session] = await Promise.all([
    getServerAgent(agentId),
    requireServerAuthSession("/agents/" + encodeURIComponent(agentId) + "/users"),
  ]);
  if (!agent) notFound();
  const canEdit = canEditWorkspaceContent(session);
  return (
    <UsersView
      key={JSON.stringify([session.user.id, session.workspace.id, canEdit])}
      canEdit={canEdit}
    />
  );
}
