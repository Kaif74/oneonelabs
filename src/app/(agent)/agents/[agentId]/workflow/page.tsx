import { notFound } from "next/navigation";
import { WorkflowView } from "@/components/workflow/workflow-view";
import { getServerAgent, getServerAuthSession } from "@/lib/oneone-api-server";
import { canUseWorkflowSimulator } from "@/lib/workflow-simulation-client";

export default async function AgentWorkflowPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [agent, { session }] = await Promise.all([getServerAgent(agentId), getServerAuthSession()]);
  if (!agent) notFound();
  const draftScope = session ? JSON.stringify([session.user.id, session.workspace.id, agent.id]) : undefined;
  return <WorkflowView agentId={agent.id} draftScope={draftScope} canSimulateRouting={canUseWorkflowSimulator(session)} />;
}
