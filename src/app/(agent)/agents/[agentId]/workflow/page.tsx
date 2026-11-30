import { notFound } from "next/navigation";
import { WorkflowView } from "@/components/workflow/workflow-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentWorkflowPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <WorkflowView agentId={agent.id} />;
}
