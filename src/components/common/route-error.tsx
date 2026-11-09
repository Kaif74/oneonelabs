"use client";

import * as React from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

/**
 * Shared route-level error boundary body.
 *
 * API failures are surfaced here as errors with a retry action. Nothing is
 * substituted from local fixtures, so an outage is never disguised as data.
 */
export function RouteError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  React.useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <div className="grid min-h-[60dvh] place-items-center px-4 py-10">
      <Card className="w-full max-w-lg">
        <CardContent className="flex flex-col items-center gap-3 p-8 text-center">
          <span className="grid size-11 place-items-center rounded-full bg-danger-soft text-danger">
            <AlertTriangle className="size-5" />
          </span>
          <h1 className="text-lg font-semibold tracking-[-0.01em]">Something went wrong</h1>
          <p className="max-w-sm text-sm leading-relaxed text-muted-foreground">
            This page could not load its data. The API returned an error, and no cached or
            sample content is shown in its place.
          </p>
          {error.digest ? (
            <p className="font-mono text-[10px] text-subtle-foreground">
              Reference {error.digest}
            </p>
          ) : null}
          <Button variant="primary" size="sm" className="mt-1" onClick={reset}>
            Try again
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
