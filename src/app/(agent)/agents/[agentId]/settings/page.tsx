import { notFound } from "next/navigation";
import { AgentSettingsView } from "@/components/agents/agent-settings-view";
import { getAgent } from "@/lib/mock-data";

export default async function AgentSettingsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = getAgent(agentId);
  if (!agent) notFound();
  return <AgentSettingsView agent={agent} />;
}
