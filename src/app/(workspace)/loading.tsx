import { Skeleton } from "@astryxdesign/core/Skeleton";
import { PageShell } from "@/components/common/page-shell";

export default function WorkspaceLoading() {
  return (
    <PageShell>
      <div className="mb-6 space-y-2.5">
        <Skeleton width={220} height={28} radius={2} index={0} />
        <Skeleton width={380} height={14} radius={2} index={1} />
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }, (_, index) => (
          <Skeleton key={index} height={104} radius={3} index={index + 2} />
        ))}
      </div>
      <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <Skeleton height={340} radius={3} index={6} />
        <Skeleton height={340} radius={3} index={7} />
      </div>
    </PageShell>
  );
}
