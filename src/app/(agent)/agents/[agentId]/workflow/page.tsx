import { notFound } from "next/navigation";
import { WorkflowView } from "@/components/workflow/workflow-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentWorkflowPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <WorkflowView agentId={agent.id} />;
}
