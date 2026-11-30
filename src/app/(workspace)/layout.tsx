import { redirect } from "next/navigation";
import { GlobalSidebar } from "@/components/shell/sidebars";
import { GlobalTopbar } from "@/components/shell/global-topbar";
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
      <div className="min-h-dvh">
        <GlobalSidebar session={session} />
        <div className="lg:pl-[248px]">
          <GlobalTopbar session={session} />
          <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
        </div>
      </div>
    </AgentDirectoryProvider>
  );
}
