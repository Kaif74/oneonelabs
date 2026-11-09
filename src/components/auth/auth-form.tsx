"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Check,
  Lock,
  Mail,
  ShieldCheck,
  Sparkles,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Heading } from "@astryxdesign/core/Heading";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { BrandMark } from "@/components/common/agent-avatar";
import { login } from "@/lib/oneone-auth";

export function AuthForm() {
  const router = useRouter();
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  function finish() {
    router.push("/");
    router.refresh();
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await login(email.trim(), password);
      toast.success("Welcome back");
      finish();
    } catch (caught) {
      const message =
        caught instanceof Error ? caught.message : "Could not reach the OneOne API";
      setError(message);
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
          <div className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface/70 px-2.5 py-1 text-[10px] font-medium text-muted-foreground backdrop-blur">
            <Sparkles className="size-3 text-[var(--color-text-accent)]" />
            Open-source voice infrastructure
          </div>
          <Heading level={1} className="mt-4 max-w-[440px]">
            Build voice agents that sound human and stay yours.
          </Heading>
          <Text type="supporting" as="p" className="mt-3 max-w-[440px]">
            Design, test, and deploy Pipecat agents with a fully open-source pipeline.
            Bring your own model keys when you want them — never because you have to.
          </Text>

          <div className="mt-7 grid gap-2.5">
            {[
              {
                icon: Zap,
                title: "One workspace, every channel",
                body: "Web, phone, SMS, and Slack share the same agent and knowledge.",
              },
              {
                icon: ShieldCheck,
                title: "Tenant isolation by default",
                body: "Workspace-scoped data, viewer roles, and hashed session tokens.",
              },
              {
                icon: Sparkles,
                title: "Local-first runtime",
                body: "Energy VAD, Whisper STT, and Flite TTS run on your own machine.",
              },
            ].map((item) => {
              const Icon = item.icon;
              return (
                <Card key={item.title} padding={3} variant="muted">
                  <div className="flex items-start gap-3">
                    <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg bg-surface-strong text-foreground">
                      <Icon className="size-3.5" />
                    </span>
                    <div>
                      <Text type="label">{item.title}</Text>
                      <Text type="supporting" as="p" className="mt-0.5">
                        {item.body}
                      </Text>
                    </div>
                  </div>
                </Card>
              );
            })}
          </div>
        </div>

        <div className="relative flex items-center gap-2 text-[10px] text-muted-foreground">
          <Check className="size-3 text-success" />
          SQLite for local development · PostgreSQL + pgvector in production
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

          <Heading level={1}>Welcome back</Heading>
          <Text type="supporting" as="p" className="mt-1">
            Sign in to your workspace.
          </Text>

          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            <TextInput
              label="Work email"
              type="email"
              value={email}
              onChange={(value) => setEmail(value)}
              placeholder="you@company.com"
              startIcon={<Mail className="size-3.5" />}
              isRequired
              autoComplete="email"
              width="100%"
            />

            <TextInput
              label="Password"
              type="password"
              value={password}
              onChange={(value) => setPassword(value)}
              placeholder="••••••••••"
              startIcon={<Lock className="size-3.5" />}
              isRequired
              autoComplete="current-password"
              width="100%"
            />

            <div className="flex justify-end">
              <Link
                href="/forgot-password"
                className="text-[11px] text-muted-foreground transition hover:text-foreground"
              >
                Forgot password?
              </Link>
            </div>

            {error ? (
              <div className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-[11px] leading-relaxed text-danger">
                {error}
              </div>
            ) : null}

            <Button
              type="submit"
              label="Sign in"
              variant="primary"
              size="lg"
              width="100%"
              isLoading={busy}
            />
          </form>

          <Text
            type="supporting"
            as="p"
            className="mt-5 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-center"
          >
            OneOne is invite-only. Ask a workspace owner to send you an invitation.
          </Text>
        </div>
      </main>
    </div>
  );
}
