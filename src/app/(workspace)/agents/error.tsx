"use client";

import { RouteError } from "@/components/common/route-error";

export default function AgentsDirectoryError({
  error,
  retry,
}: {
  error: Error & { digest?: string };
  retry: () => void;
}) {
  // Retry refetches the server-rendered directory. Reset alone re-renders the
  // same failed server payload.
  return <RouteError error={error} reset={retry} />;
}
