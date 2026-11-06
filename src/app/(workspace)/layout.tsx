import { redirect } from "next/navigation";
import { GlobalSidebar } from "@/components/shell/sidebars";
import { GlobalTopbar } from "@/components/shell/global-topbar";
import { listAgents } from "@/lib/oneone-api";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function WorkspaceLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { session, unauthorized } = await getServerAuthSession();
  if (unauthorized) redirect("/login");
  if (!session) redirect("/login");
  const auth = session;
  const agents = await listAgents();

  return (
    <div className="min-h-dvh">
      <GlobalSidebar session={auth} agents={agents} />
      <div className="lg:pl-[248px]">
        <GlobalTopbar session={auth} agents={agents} />
        <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
      </div>
    </div>
  );
}
