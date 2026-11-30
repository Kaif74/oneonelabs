import Link from "next/link";
import { cn } from "@/lib/utils";
import { LinkPending } from "./link-pending";

export interface NavTab {
  label: string;
  href: string;
  badge?: string;
}

export function LinkTabs({
  tabs,
  active,
  className,
}: {
  tabs: NavTab[];
  active: string;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "no-scrollbar -mb-px flex items-center gap-5 overflow-x-auto border-b border-border",
        className
      )}
    >
      {tabs.map((tab) => {
        const isActive = tab.label === active;
        return (
          <Link
            key={tab.label}
            href={tab.href}
            aria-current={isActive ? "page" : undefined}
            className={cn(
              "relative flex shrink-0 items-center gap-1.5 border-b-2 pb-2.5 pt-1 text-xs font-medium transition-colors",
              isActive
                ? "border-foreground text-foreground"
                : "border-transparent text-muted-foreground hover:text-foreground"
            )}
          >
            {tab.label}
            {tab.badge ? (
              <span className="rounded bg-warning-soft px-1 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-warning">
                {tab.badge}
              </span>
            ) : null}
            <LinkPending />
          </Link>
        );
      })}
    </div>
  );
}
