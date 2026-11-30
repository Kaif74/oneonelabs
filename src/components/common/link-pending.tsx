"use client";

import { useLinkStatus } from "next/link";
import { Loader2 } from "lucide-react";

export function LinkPending() {
  const { pending } = useLinkStatus();
  if (!pending) return null;

  return (
    <span role="status" className="ml-auto inline-flex shrink-0">
      <Loader2 aria-hidden className="size-3 motion-safe:animate-spin" />
      <span className="sr-only">Loading page</span>
    </span>
  );
}
