import { Skeleton } from "@astryxdesign/core/Skeleton";
import { PageShell } from "@/components/common/page-shell";

export default function AgentLoading() {
  return (
    <PageShell>
      <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-2.5">
          <Skeleton width={260} height={28} radius={2} index={0} />
          <Skeleton width={420} height={14} radius={2} index={1} />
        </div>
        <div className="flex gap-2">
          <Skeleton width={92} height={32} radius={2} index={2} />
          <Skeleton width={112} height={32} radius={2} index={3} />
        </div>
      </div>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.7fr)_minmax(0,1fr)]">
        <div className="space-y-4">
          <Skeleton height={220} radius={3} index={4} />
          <Skeleton height={260} radius={3} index={5} />
        </div>
        <div className="space-y-4">
          <Skeleton height={180} radius={3} index={6} />
          <Skeleton height={180} radius={3} index={7} />
        </div>
      </div>
    </PageShell>
  );
}
