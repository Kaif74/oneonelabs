"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, ArrowRight, Check, Loader2, Lock } from "lucide-react";
import { toast } from "sonner";
import { BrandMark } from "@/components/common/agent-avatar";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { resetPassword } from "@/lib/oneone-auth";

export function ResetPasswordForm({ token }: { token: string }) {
  const router = useRouter();
  const [password, setPassword] = React.useState("");
  const [confirm, setConfirm] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [done, setDone] = React.useState(false);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (!token) {
      setError("This reset link is missing its token. Request a new one.");
      return;
    }
    if (password !== confirm) {
      setError("The passwords do not match.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await resetPassword(token, password);
      setDone(true);
      toast.success("Password updated");
      setTimeout(() => {
        router.push("/login");
        router.refresh();
      }, 1200);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not reset the password");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-dvh items-center justify-center px-5 py-10 sm:px-10">
      <div className="w-full max-w-[400px]">
        <div className="mb-7 flex items-center gap-2">
          <BrandMark />
          <span className="text-[13px] font-semibold tracking-[-0.02em]">
            OneOne<span className="ml-1 font-normal text-muted-foreground">Labs</span>
          </span>
        </div>

        <h1 className="text-[22px] font-semibold tracking-[-0.03em]">Choose a new password</h1>
        <p className="mt-1 text-[12px] text-muted-foreground">
          Signing in with your new password will end all other sessions.
        </p>

        {done ? (
          <div className="mt-5 space-y-3">
            <div className="flex items-center gap-2 rounded-lg border border-success/20 bg-success-soft px-3 py-2.5 text-[11px] text-success">
              <Check className="size-3.5" /> Password updated. Redirecting to sign in...
            </div>
            <Button variant="secondary" size="md" className="w-full" asChild>
              <Link href="/login">
                <ArrowLeft className="size-3.5" /> Go to sign in
              </Link>
            </Button>
          </div>
        ) : (
          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            <Field label="New password" hint="12+ characters, mixed case and a digit or symbol">
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="••••••••••••"
                  className="pl-9"
                  required
                  minLength={12}
                  autoComplete="new-password"
                />
              </div>
            </Field>

            <Field label="Confirm new password">
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  type="password"
                  value={confirm}
                  onChange={(event) => setConfirm(event.target.value)}
                  placeholder="••••••••••••"
                  className="pl-9"
                  required
                  minLength={12}
                  autoComplete="new-password"
                />
              </div>
            </Field>

            {error ? (
              <div className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-[11px] leading-relaxed text-danger">
                {error}
              </div>
            ) : null}

            <Button type="submit" variant="primary" size="md" className="w-full" disabled={busy}>
              {busy ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Update password
              {!busy ? <ArrowRight className="size-3.5" /> : null}
            </Button>

            <Button variant="ghost" size="sm" className="w-full" asChild>
              <Link href="/login">
                <ArrowLeft className="size-3.5" /> Back to sign in
              </Link>
            </Button>
          </form>
        )}
      </div>
    </main>
  );
}
