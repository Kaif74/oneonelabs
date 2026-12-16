import { redirect } from "next/navigation";
import { GlobalSidebar } from "@/components/shell/sidebars";
import { GlobalTopbar } from "@/components/shell/global-topbar";
import { ShellFrame } from "@/components/shell/shell-frame";
import { AgentDirectoryProvider } from "@/components/shell/agent-directory";
import { getNavigationDirectory, getServerAuthSession } from "@/lib/oneone-api-server";

export default async function WorkspaceLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { session, unauthorized } = await getServerAuthSession();
  if (unauthorized) redirect("/login");
  if (!session) redirect("/login");
  return (
    <AgentDirectoryProvider key={`${session.user.id}:${session.workspace.id}`} directory={getNavigationDirectory(2)}>
      <ShellFrame
        sidebar={<GlobalSidebar session={session} />}
        topbar={<GlobalTopbar session={session} />}
      >
        {children}
      </ShellFrame>
    </AgentDirectoryProvider>
  );
}
