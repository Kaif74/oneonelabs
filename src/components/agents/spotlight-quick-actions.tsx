"use client";

import { ChevronRight, MessageSquareText, PhoneCall } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAgentPreview } from "./agent-preview";
import { cn } from "@/lib/utils";

export function StartConversationButton({
  className,
  label = "Start a conversation",
  size = "md",
  variant = "primary",
}: {
  className?: string;
  label?: string;
  size?: "sm" | "md" | "lg";
  variant?: "primary" | "secondary";
}) {
  const { openPreview } = useAgentPreview();
  return (
    <Button variant={variant} size={size} className={className} onClick={openPreview}>
      <PhoneCall className="size-3.5" />
      {label}
    </Button>
  );
}

export function StartConversationRow({ className }: { className?: string }) {
  const { openPreview } = useAgentPreview();
  return (
    <button
      type="button"
      onClick={openPreview}
      className={cn(
        "group flex w-full items-center gap-3 rounded-lg border border-transparent px-2 py-2 text-left transition hover:border-border hover:bg-surface",
        className
      )}
    >
      <span className="grid size-8 shrink-0 place-items-center rounded-lg border border-border bg-surface text-foreground shadow-[0_1px_1px_rgba(20,20,19,0.03)]">
        <MessageSquareText className="size-4" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-xs font-medium text-foreground">Start a conversation</span>
        <span className="block text-[10px] text-muted-foreground">
          Test the agent in a live web call
        </span>
      </span>
      <ChevronRight className="size-4 text-subtle-foreground transition group-hover:translate-x-0.5 group-hover:text-foreground" />
    </button>
  );
}
