import { cn } from "@/lib/utils";
import type { AgentColor } from "@/lib/types";

const palettes: Record<AgentColor, string> = {
  amber: "avatar-amber",
  violet: "avatar-violet",
  emerald: "avatar-emerald",
  blue: "avatar-blue",
  rose: "avatar-rose",
  stone: "avatar-stone",
};

const sizes = {
  xs: "size-6 text-[9px] rounded-md",
  sm: "size-7 text-[10px] rounded-lg",
  md: "size-9 text-[11px] rounded-lg",
  lg: "size-12 text-sm rounded-xl",
  xl: "size-16 text-lg rounded-2xl",
};

export function AgentAvatar({
  initials,
  color = "stone",
  size = "md",
  className,
  status,
}: {
  initials: string;
  color?: AgentColor;
  size?: keyof typeof sizes;
  className?: string;
  status?: "active" | "draft" | "paused";
}) {
  return (
    <span className={cn("relative inline-grid shrink-0 place-items-center", className)}>
      <span
        className={cn(
          "agent-avatar-tint grid place-items-center font-semibold tracking-[-0.02em] ring-1 ring-inset ring-border",
          palettes[color],
          sizes[size]
        )}
      >
        {initials}
      </span>
      {status ? (
        <span
          className={cn(
            "absolute -bottom-0.5 -right-0.5 size-2.5 rounded-full border-2 border-surface",
            status === "active" && "bg-success",
            status === "draft" && "bg-border-strong",
            status === "paused" && "bg-warning"
          )}
        />
      ) : null}
    </span>
  );
}

export function BrandMark({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "grid size-6 place-items-center rounded-[7px] bg-foreground text-background shadow-[inset_0_1px_0_var(--color-border)]",
        className
      )}
    >
      <span className="flex flex-col gap-[2px]">
        <span className="block h-[2px] w-3 rounded-full bg-background" />
        <span className="block h-[2px] w-2 rounded-full bg-background/75" />
        <span className="block h-[2px] w-3 rounded-full bg-background" />
      </span>
    </span>
  );
}
