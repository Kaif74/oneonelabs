import { notFound, redirect } from "next/navigation";
import { AgentSidebar } from "@/components/shell/sidebars";
import { AgentTopbar } from "@/components/shell/agent-topbar";
import { AgentPreviewProvider } from "@/components/agents/agent-preview";
import { AgentDirectoryProvider } from "@/components/shell/agent-directory";
import { getNavigationDirectory, getServerAgent, getServerAuthSession } from "@/lib/oneone-api-server";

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
    getServerAgent(agentId),
  ]);
  if (unauthorized) redirect("/login");
  if (!agent) notFound();
  if (!session) redirect("/login");
  const canStartPreview = session.role === "member" || session.role === "admin" || session.role === "owner";
  return (
    <AgentDirectoryProvider key={`${session.user.id}:${session.workspace.id}`} directory={getNavigationDirectory(100)}>
      <AgentPreviewProvider key={agent.id} agent={agent} canStartPreview={canStartPreview}>
        <div className="min-h-dvh">
          <AgentSidebar agentId={agent.id} session={session} agent={agent} />
          <div className="lg:pl-[248px]">
            <AgentTopbar agent={agent} session={session} />
            <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
          </div>
        </div>
      </AgentPreviewProvider>
    </AgentDirectoryProvider>
  );
}
