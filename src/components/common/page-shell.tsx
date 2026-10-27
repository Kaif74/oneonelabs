import { cn } from "@/lib/utils";

export function PageShell({
  children,
  className,
  narrow = false,
}: {
  children: React.ReactNode;
  className?: string;
  narrow?: boolean;
}) {
  return (
    <div
      className={cn(
        "mx-auto w-full px-4 py-6 sm:px-6 lg:px-8 lg:py-7",
        narrow ? "max-w-[1080px]" : "max-w-[1500px]",
        className
      )}
    >
      {children}
    </div>
  );
}
