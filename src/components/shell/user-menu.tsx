"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronDown, LogOut, Settings, User } from "lucide-react";
import { toast } from "sonner";
import type { AuthSession } from "@/lib/auth-types";
import { roleLabel, userInitials } from "@/lib/auth-types";
import { logout } from "@/lib/oneone-auth";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const avatarStyles: Record<string, string> = {
  blue: "bg-[linear-gradient(145deg,#d9e7ff,#c6d4f7)] text-[#23428c]",
  green: "bg-[linear-gradient(145deg,#dcf2e4,#bfe8cf)] text-[#17643a]",
  amber: "bg-[linear-gradient(145deg,#f8ebd2,#efd39d)] text-[#754807]",
  violet: "bg-[linear-gradient(145deg,#f0e8ff,#d9c8fb)] text-[#5b2ba8]",
  rose: "bg-[linear-gradient(145deg,#ffe8ea,#ffcbd1)] text-[#9c2734]",
  stone: "bg-[linear-gradient(145deg,#f0f0ec,#deded7)] text-[#4d4d47]",
};

function avatarClass(color: string) {
  return avatarStyles[color] ?? avatarStyles.blue;
}

export function UserMenu({
  session,
  variant = "topbar",
}: {
  session: AuthSession;
  variant?: "topbar" | "row";
}) {
  const router = useRouter();
  const [busy, setBusy] = React.useState(false);
  const initials = userInitials(session.user.name);

  async function handleSignOut() {
    if (busy) return;
    setBusy(true);
    try {
      await logout();
      toast.success("Signed out");
      router.push("/login");
      router.refresh();
    } finally {
      setBusy(false);
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        {variant === "topbar" ? (
          <button
            type="button"
            className={cn(
              "ml-1 grid size-8 place-items-center rounded-full text-[11px] font-semibold ring-1 ring-inset ring-black/5 transition hover:brightness-95",
              avatarClass(session.user.avatarColor)
            )}
            aria-label="Account menu"
          >
            {initials}
          </button>
        ) : (
          <button
            type="button"
            className="flex w-full items-center gap-2.5 rounded-lg border border-border bg-surface px-2 py-2 text-left shadow-[0_1px_1px_rgba(20,20,19,0.02)] transition hover:border-border-strong"
          >
            <span
              className={cn(
                "grid size-7 shrink-0 place-items-center rounded-full text-[10px] font-semibold ring-1 ring-inset ring-black/5",
                avatarClass(session.user.avatarColor)
              )}
            >
              {initials}
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[11px] font-medium">{session.user.name}</span>
              <span className="block truncate text-[10px] text-muted-foreground">
                {session.user.email}
              </span>
            </span>
            <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
          </button>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        <DropdownMenuLabel>
          <span className="block truncate text-xs font-medium text-foreground">
            {session.user.name}
          </span>
          <span className="block truncate text-[10px] font-normal text-muted-foreground">
            {session.user.email}
          </span>
        </DropdownMenuLabel>
        <div className="flex items-center gap-1.5 px-2 pb-1.5">
          <Badge variant="outline" className="text-[9px]">
            {roleLabel(session.role)}
          </Badge>
          {session.authMode === "demo" ? (
            <Badge variant="neutral" className="text-[9px]">
              Demo session
            </Badge>
          ) : null}
        </div>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => toast("Profile settings are mocked")}>
          <User className="size-3.5" /> Profile
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href="/settings">
            <Settings className="size-3.5" /> Workspace settings
          </Link>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          disabled={busy}
          onSelect={(event) => {
            event.preventDefault();
            void handleSignOut();
          }}
        >
          <LogOut className="size-3.5" /> {busy ? "Signing out..." : "Sign out"}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
