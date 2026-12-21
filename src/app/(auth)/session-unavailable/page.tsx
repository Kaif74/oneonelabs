import Link from "next/link";
import { Button } from "@/components/ui/button";
import { protectedReturnTo } from "@/lib/auth-navigation";

export default async function SessionUnavailablePage({
  searchParams,
}: {
  searchParams: Promise<{ returnTo?: string | string[] }>;
}) {
  const target = protectedReturnTo((await searchParams).returnTo) ?? "/";
  return (
    <main className="flex min-h-dvh items-center justify-center px-5 py-10">
      <section className="w-full max-w-sm rounded-xl border border-border bg-surface p-6">
        <h1 className="text-lg font-semibold tracking-tight">Could not check your session</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          OneOne is temporarily unavailable. You haven’t been signed out.
        </p>
        <Button asChild variant="primary" className="mt-4">
          <Link href={target} prefetch={false}>Try again</Link>
        </Button>
      </section>
    </main>
  );
}
