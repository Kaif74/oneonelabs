import { redirect } from "next/navigation";
import { AppShell } from "@astryxdesign/core/AppShell";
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
    <AppShell
      height="auto"
      variant="section"
      contentPadding={0}
      topNav={<GlobalTopbar session={auth} />}
      sideNav={<GlobalSidebar session={auth} agents={agents} />}
      mobileNav={{ breakpoint: "lg" }}
    >
      {children}
    </AppShell>
  );
}
