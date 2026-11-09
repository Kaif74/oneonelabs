import { Skeleton } from "@/components/ui/skeleton";
import { PageShell } from "@/components/common/page-shell";

export default function AgentLoading() {
  return (
    <PageShell>
      <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2.5">
          <Skeleton className="w-[260px] max-w-full h-[28px] rounded-xl" />
          <Skeleton className="w-[420px] max-w-full h-[14px] rounded-xl" />
        </div>
        <div className="flex gap-2">
          <Skeleton className="w-[92px] max-w-full h-[32px] rounded-xl" />
          <Skeleton className="w-[112px] max-w-full h-[32px] rounded-xl" />
        </div>
      </div>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <div className="space-y-4">
          <Skeleton className="w-full max-w-full h-[220px] rounded-xl" />
          <Skeleton className="w-full max-w-full h-[260px] rounded-xl" />
        </div>
        <div className="space-y-4">
          <Skeleton className="w-full max-w-full h-[180px] rounded-xl" />
          <Skeleton className="w-full max-w-full h-[180px] rounded-xl" />
        </div>
      </div>
    </PageShell>
  );
}
