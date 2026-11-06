import { notFound } from "next/navigation";
import { GuardrailsView } from "@/components/guardrails/guardrails-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentGuardrailsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <GuardrailsView agentId={agent.id} />;
}
