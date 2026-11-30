import { notFound } from "next/navigation";
import { ProceduresView } from "@/components/procedures/procedures-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentProceduresPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <ProceduresView agentId={agent.id} />;
}
