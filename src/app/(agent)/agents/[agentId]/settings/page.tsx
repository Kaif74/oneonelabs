import { notFound } from "next/navigation";
import { AgentSettingsView } from "@/components/agents/agent-settings-view";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentSettingsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getAgentFromApi(agentId);
  if (!agent) notFound();
  return <AgentSettingsView agent={agent} />;
}
