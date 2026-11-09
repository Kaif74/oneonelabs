"use client";

import { BookOpen, Command } from "lucide-react";
import { usePathname } from "next/navigation";
import { TopNav, TopNavHeading } from "@astryxdesign/core/TopNav";
import { Button } from "@astryxdesign/core/Button";
import type { AuthSession } from "@/lib/auth-types";
import { useCommandMenu } from "./command-menu";
import { UserMenu } from "./user-menu";

const titles: Record<string, string> = {
  "/": "Home",
  "/agents": "Agents",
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
  "/outbound": "Outbound",
  "/settings": "Settings",
};

export function GlobalTopbar({ session }: { session: AuthSession }) {
  const pathname = usePathname();
  const { setOpen } = useCommandMenu();
  const title = titles[pathname] ?? "Workspace";

  return (
    <TopNav
      label="Workspace"
      heading={<TopNavHeading heading={title} />}
      endContent={
        <div className="flex items-center gap-1.5">
          <Button
            label="Search"
            variant="secondary"
            size="sm"
            icon={<Command className="size-3.5" />}
            tooltip="Search the workspace (⌘K)"
            className="hidden md:inline-flex"
            onClick={() => setOpen(true)}
          />
          <Button
            label="Docs"
            variant="ghost"
            size="sm"
            icon={<BookOpen className="size-3.5" />}
            className="hidden lg:inline-flex"
            href="https://docs.pipecat.ai"
            target="_blank"
            rel="noreferrer"
          />
          <UserMenu session={session} />
        </div>
      }
    />
  );
}
