import { cn } from "@/lib/utils";
import type { AgentColor } from "@/lib/types";

const palettes: Record<AgentColor, { background: string; color: string }> = {
  amber: {
    background: "linear-gradient(145deg, #f8ebd2 0%, #efd39d 100%)",
    color: "#754807",
  },
  violet: {
    background: "linear-gradient(145deg, #f0e8ff 0%, #d9c8fb 100%)",
    color: "#5b2ba8",
  },
  emerald: {
    background: "linear-gradient(145deg, #e2f6ea 0%, #bfe8cf 100%)",
    color: "#14683a",
  },
  blue: {
    background: "linear-gradient(145deg, #e6efff 0%, #c6dcff 100%)",
    color: "#1e4fa8",
  },
  rose: {
    background: "linear-gradient(145deg, #ffe8ea 0%, #ffcbd1 100%)",
    color: "#9c2734",
  },
  stone: {
    background: "linear-gradient(145deg, #f0f0ec 0%, #deded7 100%)",
    color: "#4d4d47",
  },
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
  const palette = palettes[color];
  return (
    <span className={cn("relative inline-grid shrink-0 place-items-center", className)}>
      <span
        className={cn(
          "grid place-items-center font-semibold tracking-[-0.02em] ring-1 ring-inset ring-black/5",
          sizes[size]
        )}
        style={{ background: palette.background, color: palette.color }}
      >
        {initials}
      </span>
      {status ? (
        <span
          className={cn(
            "absolute -bottom-0.5 -right-0.5 size-2.5 rounded-full border-2 border-white",
            status === "active" && "bg-success",
            status === "draft" && "bg-[#d1d0ca]",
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
        "grid size-6 place-items-center rounded-[7px] bg-foreground text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.15)]",
        className
      )}
    >
      <span className="flex flex-col gap-[2px]">
        <span className="block h-[2px] w-3 rounded-full bg-white" />
        <span className="block h-[2px] w-2 rounded-full bg-white/75" />
        <span className="block h-[2px] w-3 rounded-full bg-white" />
      </span>
    </span>
  );
}
