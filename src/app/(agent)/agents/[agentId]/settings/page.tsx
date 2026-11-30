import { notFound } from "next/navigation";
import { AgentSettingsView } from "@/components/agents/agent-settings-view";
import { getServerAgent } from "@/lib/oneone-api-server";

export default async function AgentSettingsPage({
  params,
}: {
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = await getServerAgent(agentId);
  if (!agent) notFound();
  return <AgentSettingsView agent={agent} />;
}
