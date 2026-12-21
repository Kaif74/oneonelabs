"use client";

import * as React from "react";
import Link from "next/link";
import { ArrowLeft, ArrowRight, Loader2, Mail } from "lucide-react";
import { BrandMark } from "@/components/common/agent-avatar";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { requestPasswordReset } from "@/lib/oneone-auth";

export function ForgotPasswordForm() {
  const [email, setEmail] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [sent, setSent] = React.useState(false);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await requestPasswordReset(email.trim());
      setSent(true);
    } catch (caught) {
      setError(
        caught instanceof Error ? caught.message : "Could not request a password reset"
      );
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

        <h1 className="text-[22px] font-semibold tracking-[-0.03em]">Reset your password</h1>
        <p className="mt-1 text-[12px] text-muted-foreground">
          Enter your work email and we will send a single-use reset link.
        </p>

        {sent ? (
          <div className="mt-5 space-y-3">
            <div className="rounded-lg border border-success/20 bg-success-soft px-3 py-2.5 text-[11px] leading-relaxed text-success">
              If an account exists for {email.trim()}, a reset link is on its way. The link
              expires in 60 minutes.
            </div>
            <Button variant="secondary" size="md" className="w-full" asChild>
              <Link href="/login">
                <ArrowLeft className="size-3.5" /> Back to sign in
              </Link>
            </Button>
          </div>
        ) : (
          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            <Field label="Work email">
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  type="email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="you@company.com"
                  className="pl-9"
                  required
                  autoComplete="email"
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
              Send reset link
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
