import { redirect } from "next/navigation";
import { GlobalSidebar } from "@/components/shell/sidebars";
import { GlobalTopbar } from "@/components/shell/global-topbar";
import { fallbackAuthSession } from "@/lib/auth-types";
import { getServerAuthSession } from "@/lib/oneone-api-server";

export default async function WorkspaceLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const { session, unauthorized } = await getServerAuthSession();
  if (unauthorized) redirect("/login");
  const auth = session ?? fallbackAuthSession;

  return (
    <div className="min-h-dvh">
      <GlobalSidebar session={auth} />
      <div className="lg:pl-[248px]">
        <GlobalTopbar session={auth} />
        <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
      </div>
    </div>
  );
}
