import * as React from "react";
import { cn } from "@/lib/utils";

type BadgeVariant =
  | "neutral"
  | "success"
  | "warning"
  | "danger"
  | "info"
  | "purple"
  | "outline"
  | "dark";

const variants: Record<BadgeVariant, string> = {
  neutral: "bg-surface-strong text-muted-foreground",
  success: "bg-success-soft text-success",
  warning: "bg-warning-soft text-warning",
  danger: "bg-danger-soft text-danger",
  info: "bg-info-soft text-info",
  purple: "bg-purple-subtle text-purple-vivid",
  outline: "border border-border bg-surface text-muted-foreground",
  dark: "bg-foreground text-background",
};

const dotColors: Record<BadgeVariant, string> = {
  neutral: "bg-muted-foreground",
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-danger",
  info: "bg-info",
  purple: "bg-purple-vivid",
  outline: "bg-muted-foreground",
  dark: "bg-background",
};

export function Badge({
  className,
  variant = "neutral",
  dot = false,
  children,
}: React.HTMLAttributes<HTMLSpanElement> & {
  variant?: BadgeVariant;
  dot?: boolean;
}) {
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center gap-1.5 whitespace-nowrap rounded-md px-1.5 text-[11px] font-medium leading-none",
        variants[variant],
        className
      )}
    >
      {dot ? (
        <span className={cn("size-1.5 shrink-0 rounded-full", dotColors[variant])} />
      ) : null}
      {children}
    </span>
  );
}
