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
  hintId,
  ...props
}: React.ComponentProps<"label"> & { hint?: string; hintId?: string }) {
  return (
    <div className="mb-1.5 flex items-center justify-between gap-3">
      <label className={cn("text-xs font-medium text-foreground", className)} {...props}>
        {children}
      </label>
      {hint ? <span id={hintId} className="text-[11px] text-subtle-foreground">{hint}</span> : null}
    </div>
  );
}

type FieldControlProps = {
  id: string;
  "aria-describedby"?: string;
  "aria-invalid"?: true;
};

type FieldProps = {
  label: string;
  hint?: string;
  description?: string;
  error?: string | null;
  className?: string;
} & (
  | { htmlFor?: string; children: React.ReactNode; renderControl?: never }
  | { htmlFor: string; children?: never; renderControl: (props: FieldControlProps) => React.ReactNode }
);

export function Field(props: FieldProps) {
  const { label, hint, description, error, className, htmlFor } = props;
  const hintId = hint && htmlFor ? `${htmlFor}-hint` : undefined;
  const descriptionId = description && htmlFor ? `${htmlFor}-description` : undefined;
  const errorId = error && htmlFor ? `${htmlFor}-error` : undefined;
  return (
    <div className={className}>
      <Label htmlFor={htmlFor} hint={hint} hintId={hintId}>{label}</Label>
      {props.renderControl
        ? props.renderControl({
          id: props.htmlFor,
          "aria-describedby": [hintId, descriptionId, errorId].filter(Boolean).join(" ") || undefined,
          "aria-invalid": error ? true : undefined,
        })
        : props.children}
      {description ? (
        <p id={descriptionId} className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">{description}</p>
      ) : null}
      {error ? (
        <p id={errorId} role="alert" className="mt-1.5 text-[11px] leading-relaxed text-danger">{error}</p>
      ) : null}
    </div>
  );
}
