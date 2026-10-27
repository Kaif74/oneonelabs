import { notFound } from "next/navigation";
import { WorkflowView } from "@/components/workflow/workflow-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentWorkflowPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <WorkflowView agentId={agent.id} />;
}
