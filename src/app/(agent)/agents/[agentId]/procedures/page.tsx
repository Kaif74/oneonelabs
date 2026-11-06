import { notFound } from "next/navigation";
import { ProceduresView } from "@/components/procedures/procedures-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentProceduresPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <ProceduresView agentId={agent.id} />;
}
