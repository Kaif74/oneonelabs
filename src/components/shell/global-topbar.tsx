"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Bell,
  BookOpen,
  ChevronDown,
  Command,
  Compass,
  ExternalLink,
  Home,
  LogOut,
  Menu,
  MessageSquare,
  Settings,
  Sparkles,
  User,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { GlobalSidebarContent } from "./sidebars";
import { useCommandMenu } from "./command-menu";

const titles: Record<string, string> = {
  "/": "Home",
  "/agents": "Agents",
  "/architect": "Architect",
  "/issues": "Issues",
  "/conversations": "Conversations",
  "/users": "Users",
  "/tests": "Tests",
  "/knowledge-base": "Knowledge Base",
  "/tools": "Tools",
  "/integrations": "Integrations",
  "/voices": "Voices",
  "/channels": "Channels",
  "/phone-numbers": "Phone Numbers",
  "/whatsapp": "WhatsApp",
  "/outbound": "Outbound",
  "/settings": "Settings",
};

export function GlobalTopbar() {
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const { setOpen } = useCommandMenu();
  const title = titles[pathname] ?? "Workspace";

  return (
    <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-4 border-b border-border bg-background/90 px-4 backdrop-blur-md lg:px-6">
      <div className="flex min-w-0 items-center gap-2">
        <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            className="grid size-8 place-items-center rounded-md text-muted-foreground hover:bg-surface-strong lg:hidden"
            aria-label="Open navigation"
          >
            <Menu className="size-4" />
          </button>
          <SheetContent side="left" className="max-w-[280px] p-0" hideClose>
            <SheetTitle className="sr-only">Navigation</SheetTitle>
            <GlobalSidebarContent onNavigate={() => setMobileOpen(false)} />
          </SheetContent>
        </Sheet>
        <div className="flex items-center gap-2 text-[13px]">
          <Home className="size-3.5 text-muted-foreground" />
          <span className="font-medium text-foreground">{title}</span>
        </div>
      </div>

      <div className="flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => setOpen(true)}
          className="mr-1 hidden h-8 items-center gap-2 rounded-lg border border-border bg-surface px-2.5 text-xs text-muted-foreground transition hover:border-border-strong md:flex"
        >
          <Command className="size-3" />
          <span>Search</span>
          <kbd className="ml-1 rounded border border-border bg-surface-subtle px-1 font-mono text-[9px]">
            ⌘K
          </kbd>
        </button>
        <Button variant="ghost" size="sm" className="hidden xl:inline-flex">
          <Sparkles className="size-3.5" /> What&apos;s new
        </Button>
        <Button variant="ghost" size="sm" className="hidden lg:inline-flex">
          <MessageSquare className="size-3.5" /> Feedback
        </Button>
        <Button variant="ghost" size="sm" className="hidden lg:inline-flex" asChild>
          <a href="https://docs.pipecat.ai" target="_blank" rel="noreferrer">
            <BookOpen className="size-3.5" /> Docs
            <ExternalLink className="size-2.5 opacity-50" />
          </a>
        </Button>
        <Button variant="architect" size="sm" asChild className="hidden md:inline-flex">
          <Link href="/architect">
            <Compass className="size-3.5 text-[#6d4aff]" />
            Build with Architect
          </Link>
        </Button>
        <Button variant="ghost" size="icon-sm" className="relative" aria-label="Notifications">
          <Bell className="size-4" />
          <span className="absolute right-1.5 top-1.5 size-1.5 rounded-full bg-[#6d4aff]" />
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="ml-1 grid size-8 place-items-center rounded-full bg-[linear-gradient(145deg,#d9e7ff,#c6d4f7)] text-[11px] font-semibold text-[#23428c] ring-1 ring-inset ring-black/5 transition hover:brightness-95"
            >
              IN
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-52">
            <DropdownMenuLabel>Inni</DropdownMenuLabel>
            <DropdownMenuItem>
              <User className="size-3.5" /> Profile
            </DropdownMenuItem>
            <DropdownMenuItem asChild>
              <Link href="/settings">
                <Settings className="size-3.5" /> Workspace settings
              </Link>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem>
              <LogOut className="size-3.5" /> Sign out
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  );
}
