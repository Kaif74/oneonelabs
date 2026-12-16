"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { BookOpen, ChevronRight } from "lucide-react";
import type { AuthSession } from "@/lib/auth-types";
import { workspaceNavTitle } from "@/lib/nav";
import { CommandMenuButton } from "./command-menu";
import { NavigationDrawer } from "./navigation-drawer";
import { GlobalSidebarContent } from "./sidebars";
import { UserMenu } from "./user-menu";

export function GlobalTopbar({ session }: { session: AuthSession }) {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const section = searchParams.getAll("section").length === 1 ? searchParams.get("section") : null;
  const title = workspaceNavTitle(pathname, section);

  return (
    <header className="app-topbar">
      <div className="flex min-w-0 items-center gap-2">
        <NavigationDrawer label="Workspace navigation">
          {(onNavigate, onOpenSearch) => (
            <GlobalSidebarContent session={session} onNavigate={onNavigate} onOpenSearch={onOpenSearch} />
          )}
        </NavigationDrawer>
        <p className="app-breadcrumb" aria-label={"Workspace: " + title}>
          <span className="hidden text-muted-foreground sm:inline">Workspace</span>
          <ChevronRight aria-hidden="true" className="hidden size-3.5 text-muted-foreground sm:block" />
          <span className="min-w-0 truncate font-semibold">{title}</span>
        </p>
      </div>
      <div className="flex shrink-0 items-center gap-2">
        <CommandMenuButton variant="topbar" />
        <Link href="/developers" className="app-shell-action hidden sm:inline-flex">
          <BookOpen aria-hidden="true" className="size-4" /> Docs
        </Link>
        <UserMenu session={session} />
      </div>
    </header>
  );
}
