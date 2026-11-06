import { notFound, redirect } from "next/navigation";
import { AgentSidebar } from "@/components/shell/sidebars";
import { AgentTopbar } from "@/components/shell/agent-topbar";
import { AgentPreviewProvider } from "@/components/agents/agent-preview";
import { getAgentFromApi, listAgents } from "@/lib/oneone-api";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function AgentLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [{ session, unauthorized }, agent] = await Promise.all([
    getServerAuthSession(),
    getAgentFromApi(agentId),
  ]);
  if (unauthorized) redirect("/login");
  if (!agent) notFound();
  if (!session) redirect("/login");
  const auth = session;
  const agents = await listAgents();

  return (
    <AgentPreviewProvider agent={agent}>
      <div className="min-h-dvh">
        <AgentSidebar agentId={agent.id} session={auth} agents={agents} agent={agent} />
        <div className="lg:pl-[248px]">
          <AgentTopbar agent={agent} session={auth} agents={agents} />
          <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
        </div>
      </div>
    </AgentPreviewProvider>
  );
}
