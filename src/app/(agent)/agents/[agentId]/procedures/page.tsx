import { notFound } from "next/navigation";
import { ProceduresView } from "@/components/procedures/procedures-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentProceduresPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <ProceduresView agentId={agent.id} />;
}
