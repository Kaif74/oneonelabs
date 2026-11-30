import { notFound } from "next/navigation";
import { GuardrailsView } from "@/components/guardrails/guardrails-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentGuardrailsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <GuardrailsView agentId={agent.id} />;
}
