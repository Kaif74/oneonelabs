import { notFound, redirect } from "next/navigation";
import { AgentSidebar } from "@/components/shell/sidebars";
import { AgentTopbar } from "@/components/shell/agent-topbar";
import { AgentPreviewProvider } from "@/components/agents/agent-preview";
import { getAgent } from "@/lib/mock-data";
import { fallbackAuthSession } from "@/lib/auth-types";
import { getAgentFromApi } from "@/lib/oneone-api";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function AgentLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ agentId: string }>;
}) {
  const { agentId } = await params;
  const [{ session, unauthorized }, agentResult] = await Promise.all([
    getServerAuthSession(),
    getAgentFromApi(agentId),
  ]);
  if (unauthorized) redirect("/login");
  const agent = agentResult ?? getAgent(agentId);
  if (!agent) notFound();
  const auth = session ?? fallbackAuthSession;

  return (
    <AgentPreviewProvider agent={agent}>
      <div className="min-h-dvh">
        <AgentSidebar agentId={agent.id} session={auth} />
        <div className="lg:pl-[248px]">
          <AgentTopbar agent={agent} session={auth} />
          <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
        </div>
      </div>
    </AgentPreviewProvider>
  );
}
