import type { ReactNode } from "react";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { cn } from "@/lib/utils";

export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
  className,
  children,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  eyebrow?: ReactNode;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <div className={cn("mb-6", className)}>
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          {eyebrow ? (
            <div className="mb-1.5 flex items-center gap-2 text-[11px] font-medium text-muted-foreground">
              {eyebrow}
            </div>
          ) : null}
          <Heading level={1}>{title}</Heading>
          {description ? (
            <Text type="supporting" as="p" className="mt-1 max-w-2xl">
              {description}
            </Text>
          ) : null}
        </div>
        {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
      </div>
      {children}
    </div>
  );
}

export function SectionHeading({
  title,
  description,
  actions,
  className,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("mb-3 flex items-end justify-between gap-4", className)}>
      <div>
        <Heading level={2}>{title}</Heading>
        {description ? (
          <Text type="supporting" as="p" className="mt-0.5">
            {description}
          </Text>
        ) : null}
      </div>
      {actions}
    </div>
  );
}
