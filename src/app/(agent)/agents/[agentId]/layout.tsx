import { notFound, redirect } from "next/navigation";
import { AgentSidebar } from "@/components/shell/sidebars";
import { AgentTopbar } from "@/components/shell/agent-topbar";
import { ShellFrame } from "@/components/shell/shell-frame";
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
  return (
    <AgentDirectoryProvider key={`${session.user.id}:${session.workspace.id}`} directory={getNavigationDirectory(100)}>
      <AgentPreviewProvider agent={agent}>
        <ShellFrame
          sidebar={<AgentSidebar session={session} agent={agent} />}
          topbar={<AgentTopbar agent={agent} session={session} />}
        >
          {children}
        </ShellFrame>
      </AgentPreviewProvider>
    </AgentDirectoryProvider>
  );
}
