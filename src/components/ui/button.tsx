import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cn } from "@/lib/utils";

type Variant =
  | "primary"
  | "secondary"
  | "outline"
  | "ghost"
  | "subtle"
  | "danger"
  | "architect"
  | "link";
type Size = "xs" | "sm" | "md" | "lg" | "icon" | "icon-sm";

const variantClasses: Record<Variant, string> = {
  primary:
    "bg-foreground text-on-accent shadow-[inset_0_1px_0_var(--color-border)] hover:opacity-90 active:opacity-100",
  secondary:
    "border border-border bg-surface text-foreground shadow-[0_1px_2px_var(--color-shadow)] hover:border-border-strong hover:bg-surface-subtle",
  outline:
    "border border-border-strong bg-transparent text-foreground hover:bg-surface-subtle",
  ghost: "text-muted-foreground hover:bg-surface-strong hover:text-foreground",
  subtle: "bg-surface-strong text-foreground hover:brightness-95",
  danger: "bg-danger text-on-error hover:brightness-95",
  architect:
    "border border-transparent bg-surface text-foreground shadow-[0_1px_2px_var(--color-shadow)] [background:linear-gradient(var(--color-background-surface),var(--color-background-surface))_padding-box,linear-gradient(110deg,var(--color-border-blue),var(--color-border-purple),var(--color-border-green))_border-box] hover:brightness-[0.985]",
  link: "h-auto p-0 text-foreground underline-offset-4 hover:underline",
};

const sizeClasses: Record<Size, string> = {
  xs: "h-7 gap-1 rounded-md px-2 text-xs",
  sm: "h-8 gap-1.5 rounded-lg px-2.5 text-xs",
  md: "h-9 gap-1.5 rounded-lg px-3.5 text-[13px]",
  lg: "h-10 gap-2 rounded-lg px-4 text-sm",
  icon: "size-9 rounded-lg",
  "icon-sm": "size-8 rounded-lg",
};

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  asChild?: boolean;
}

export function Button({
  className,
  variant = "secondary",
  size = "md",
  asChild = false,
  type,
  ...props
}: ButtonProps) {
  const Comp = asChild ? Slot : "button";
  return (
    <Comp
      type={asChild ? undefined : type ?? "button"}
      className={cn(
        "inline-flex shrink-0 select-none items-center justify-center whitespace-nowrap font-medium transition-[background-color,border-color,color,box-shadow,filter] duration-150 disabled:pointer-events-none disabled:opacity-45",
        variantClasses[variant],
        sizeClasses[size],
        className
      )}
      {...props}
    />
  );
}
