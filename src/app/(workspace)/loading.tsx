import { Skeleton } from "@/components/ui/skeleton";
import { PageShell } from "@/components/common/page-shell";

export default function WorkspaceLoading() {
  return (
    <PageShell>
      <div className="mb-6 space-y-2.5">
        <Skeleton className="w-[220px] max-w-full h-[28px] rounded-xl" />
        <Skeleton className="w-[380px] max-w-full h-[14px] rounded-xl" />
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }, (_, index) => (
          <Skeleton key={index} className="w-full max-w-full h-[104px] rounded-xl" />
        ))}
      </div>
      <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Skeleton className="w-full max-w-full h-[340px] rounded-xl" />
        <Skeleton className="w-full max-w-full h-[340px] rounded-xl" />
      </div>
    </PageShell>
  );
}
