import { notFound } from "next/navigation";
import { GuardrailsView } from "@/components/guardrails/guardrails-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentGuardrailsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <GuardrailsView />;
}
