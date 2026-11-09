"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, Loader2, Lock, User } from "lucide-react";
import { toast } from "sonner";
import { BrandMark } from "@/components/common/agent-avatar";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { acceptInvite } from "@/lib/oneone-auth";

export function AcceptInviteForm({ token }: { token: string }) {
  const router = useRouter();
  const [name, setName] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (!token) {
      setError("This invitation link is missing its token. Ask your administrator to resend it.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await acceptInvite({ token, name: name.trim(), password });
      toast.success("Invitation accepted");
      router.push("/");
      router.refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not accept the invitation");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid min-h-dvh lg:grid-cols-[1.05fr_minmax(480px,0.95fr)]">
      <aside className="relative hidden overflow-hidden border-r border-border bg-[linear-gradient(145deg,var(--color-background-body)_0%,var(--color-background-muted)_55%,var(--color-accent-muted)_100%)] p-10 lg:flex lg:flex-col">
        <div className="dot-grid absolute inset-0 opacity-60" />
        <div className="relative flex items-center gap-2">
          <BrandMark className="size-7" />
          <span className="text-sm font-semibold tracking-[-0.02em]">
            OneOne<span className="ml-1 font-normal text-muted-foreground">Labs</span>
          </span>
        </div>
        <div className="relative my-auto max-w-[440px]">
          <h1 className="text-balance text-[34px] font-semibold leading-[1.08] tracking-[-0.045em]">
            You&apos;ve been invited.
          </h1>
          <p className="mt-3 text-[13px] leading-relaxed text-muted-foreground">
            Set your name and password to join the workspace. Invitations are single-use and
            expire 72 hours after they are sent.
          </p>
        </div>
      </aside>

      <main className="flex min-h-dvh items-center justify-center px-5 py-10 sm:px-10">
        <div className="w-full max-w-[400px]">
          <div className="mb-7 flex items-center gap-2 lg:hidden">
            <BrandMark />
            <span className="text-[13px] font-semibold tracking-[-0.02em]">
              OneOne<span className="ml-1 font-normal text-muted-foreground">Labs</span>
            </span>
          </div>

          <h2 className="text-[22px] font-semibold tracking-[-0.03em]">Accept your invitation</h2>
          <p className="mt-1 text-[12px] text-muted-foreground">
            Create your account to join the workspace.
          </p>

          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            <Field label="Your name">
              <div className="relative">
                <User className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  placeholder="Your name"
                  className="pl-9"
                  required
                  autoComplete="name"
                />
              </div>
            </Field>

            <Field label="Password" hint="12+ characters, mixed case and a digit or symbol">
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

            {error ? (
              <div className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-[11px] leading-relaxed text-danger">
                {error}
              </div>
            ) : null}

            <Button type="submit" variant="primary" size="md" className="w-full" disabled={busy}>
              {busy ? <Loader2 className="size-3.5 animate-spin" /> : null}
              Accept invitation
              {!busy ? <ArrowRight className="size-3.5" /> : null}
            </Button>
          </form>
        </div>
      </main>
    </div>
  );
}
