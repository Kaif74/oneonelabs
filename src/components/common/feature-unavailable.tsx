import Link from "next/link";
import { Lock } from "lucide-react";
import { PageShell } from "@/components/common/page-shell";
import { PageHeader } from "@/components/common/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

export function FeatureUnavailable({
  title,
  description,
  reason,
}: {
  title: string;
  description: string;
  reason: string;
}) {
  return (
    <PageShell>
      <PageHeader title={title} description={description} />
      <Card className="border-dashed">
        <CardContent className="flex flex-col items-center justify-center gap-3 px-6 py-16 text-center">
          <span className="grid size-10 place-items-center rounded-full border border-border bg-surface-subtle">
            <Lock className="size-4 text-muted-foreground" />
          </span>
          <div className="max-w-md">
            <h2 className="text-sm font-semibold">Not available in this deployment</h2>
            <p className="mt-1.5 text-[11px] leading-relaxed text-muted-foreground">{reason}</p>
          </div>
          <Button variant="secondary" size="sm" asChild>
            <Link href="/">Back to workspace</Link>
          </Button>
        </CardContent>
      </Card>
    </PageShell>
  );
}
