import * as React from "react";
import { cn } from "@/lib/utils";

export function Input({ className, type, ...props }: React.ComponentProps<"input">) {
  return (
    <input
      type={type}
      className={cn(
        "h-9 w-full rounded-lg border border-border bg-surface px-3 text-[13px] text-foreground shadow-[0_1px_1px_rgba(20,20,19,0.02)] outline-none transition placeholder:text-subtle-foreground focus:border-border-strong focus:ring-2 focus:ring-[#e9e8e3] disabled:cursor-not-allowed disabled:opacity-50",
        className
      )}
      {...props}
    />
  );
}

export function Textarea({ className, ...props }: React.ComponentProps<"textarea">) {
  return (
    <textarea
      className={cn(
        "min-h-24 w-full resize-y rounded-lg border border-border bg-surface px-3 py-2.5 text-[13px] leading-relaxed text-foreground shadow-[0_1px_1px_rgba(20,20,19,0.02)] outline-none transition placeholder:text-subtle-foreground focus:border-border-strong focus:ring-2 focus:ring-[#e9e8e3] disabled:cursor-not-allowed disabled:opacity-50",
        className
      )}
      {...props}
    />
  );
}

export function Label({
  className,
  children,
  hint,
  ...props
}: React.ComponentProps<"label"> & { hint?: string }) {
  return (
    <div className="mb-1.5 flex items-center justify-between gap-3">
      <label className={cn("text-xs font-medium text-foreground", className)} {...props}>
        {children}
      </label>
      {hint ? <span className="text-[11px] text-subtle-foreground">{hint}</span> : null}
    </div>
  );
}

export function Field({
  label,
  hint,
  description,
  children,
  className,
}: {
  label: string;
  hint?: string;
  description?: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      <Label hint={hint}>{label}</Label>
      {children}
      {description ? (
        <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">{description}</p>
      ) : null}
    </div>
  );
}
