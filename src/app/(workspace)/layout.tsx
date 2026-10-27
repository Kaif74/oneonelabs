import { GlobalSidebar } from "@/components/shell/sidebars";
import { GlobalTopbar } from "@/components/shell/global-topbar";

export default function WorkspaceLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-dvh">
      <GlobalSidebar />
      <div className="lg:pl-[248px]">
        <GlobalTopbar />
        <main className="min-h-[calc(100dvh-3.5rem)]">{children}</main>
      </div>
    </div>
  );
}
