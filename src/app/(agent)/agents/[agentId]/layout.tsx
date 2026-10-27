import { notFound } from "next/navigation";
import { AgentSidebar } from "@/components/shell/sidebars";
import { AgentTopbar } from "@/components/shell/agent-topbar";
import { AgentPreviewProvider } from "@/components/agents/agent-preview";
import { getAgent } from "@/lib/mock-data";
import { getAgentFromApi } from "@/lib/oneone-api";

export default async function AgentLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const agent = (await getAgentFromApi(agentId)) ?? getAgent(agentId);
  if (!agent) notFound();

  return (
    <AgentPreviewProvider agent={agent}>
      <div className="min-h-dvh">
        <AgentSidebar agentId={agent.id} />
        <div className="lg:pl-[248px]">
          <AgentTopbar agent={agent} />
          <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
        </div>
      </div>
    </AgentPreviewProvider>
  );
}
