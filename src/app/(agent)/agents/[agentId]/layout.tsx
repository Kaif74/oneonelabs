import { notFound, redirect } from "next/navigation";
import { AppShell } from "@astryxdesign/core/AppShell";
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
      <AppShell
        height="auto"
        variant="section"
        contentPadding={0}
        topNav={<AgentTopbar agent={agent} session={auth} />}
        sideNav={
          <AgentSidebar
            agentId={agent.id}
            session={auth}
            agents={agents}
            agent={agent}
          />
        }
        mobileNav={{ breakpoint: "lg" }}
      >
        {children}
      </AppShell>
    </AgentPreviewProvider>
  );
}
