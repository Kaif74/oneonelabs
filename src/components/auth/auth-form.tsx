"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  Check,
  Loader2,
  Lock,
  Mail,
  ShieldCheck,
  Sparkles,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { BrandMark } from "@/components/common/agent-avatar";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { login, register } from "@/lib/oneone-auth";

export function AuthForm({
  mode = "login",
  returnTo = "/",
}: {
  mode?: "login" | "register";
  returnTo?: string;
}) {
  const isRegister = mode === "register";
  const router = useRouter();
  const [name, setName] = React.useState("");
  const [workspaceName, setWorkspaceName] = React.useState("");
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  function finish() {
    router.push(returnTo);
    router.refresh();
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (isRegister && (!name.trim() || !workspaceName.trim())) {
      setError("Enter your name and workspace name.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (isRegister) {
        await register({
          name: name.trim(),
          workspaceName: workspaceName.trim(),
          email: email.trim(),
          password,
        });
      } else {
        await login(email.trim(), password);
      }
      toast.success(isRegister ? "Your workspace is ready" : "Welcome back");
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
      <aside className="relative hidden overflow-hidden border-r border-border bg-[linear-gradient(145deg,#f7f6f1_0%,#f1f0ea_55%,#ece9f7_100%)] p-10 lg:flex lg:flex-col">
        <div className="dot-grid absolute inset-0 opacity-60" />
        <div className="relative flex items-center gap-2">
          <BrandMark className="size-7" />
          <span className="text-sm font-semibold tracking-[-0.02em]">
            OneOne<span className="ml-1 font-normal text-muted-foreground">Labs</span>
          </span>
        </div>

        <div className="relative my-auto max-w-[440px]">
          <div className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface/70 px-2.5 py-1 text-[10px] font-medium text-muted-foreground backdrop-blur">
            <Sparkles className="size-3 text-[#6d4aff]" />
            Open-source voice infrastructure
          </div>
          <h1 className="mt-4 text-balance text-[34px] font-semibold leading-[1.08] tracking-[-0.045em]">
            Build voice agents that sound human and stay yours.
          </h1>
          <p className="mt-3 text-[13px] leading-relaxed text-muted-foreground">
            Design, test, and deploy Pipecat agents with a fully open-source pipeline. Bring
            your own model keys when you want them — never because you have to.
          </p>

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
                <div
                  key={item.title}
                  className="flex items-start gap-3 rounded-xl border border-border bg-surface/65 p-3 backdrop-blur"
                >
                  <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg bg-surface-strong text-foreground">
                    <Icon className="size-3.5" />
                  </span>
                  <div>
                    <div className="text-[11px] font-medium">{item.title}</div>
                    <div className="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">
                      {item.body}
                    </div>
                  </div>
                </div>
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

          <h2 className="text-[22px] font-semibold tracking-[-0.03em]">{isRegister ? "Create your account" : "Welcome back"}</h2>
          <p className="mt-1 text-[12px] text-muted-foreground">
            {isRegister ? "Start building agents in your own workspace." : "Sign in to your workspace."}
          </p>

          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            {isRegister ? (
              <>
                <Field label="Full name">
                  <Input
                    id="signup-name"
                    aria-label="Full name"
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                    autoComplete="name"
                    maxLength={120}
                    required
                  />
                </Field>
                <Field label="Workspace name">
                  <Input
                    id="signup-workspace"
                    aria-label="Workspace name"
                    value={workspaceName}
                    onChange={(event) => setWorkspaceName(event.target.value)}
                    autoComplete="organization"
                    maxLength={120}
                    required
                  />
                </Field>
              </>
            ) : null}
            <Field label="Work email">
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  type="email"
                  aria-label="Work email"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  placeholder="you@company.com"
                  className="pl-9"
                  required
                  autoComplete="email"
                />
              </div>
            </Field>

            <Field label="Password" description={isRegister ? "Use 12?200 characters and at least three of: lowercase, uppercase, numbers, symbols." : undefined}>
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  type="password"
                  aria-label="Password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="••••••••••"
                  className="pl-9"
                  required
                  minLength={isRegister ? 12 : 1}
                  maxLength={200}
                  autoComplete={isRegister ? "new-password" : "current-password"}
                />
              </div>
            </Field>

            {!isRegister ? <div className="flex justify-end">
              <Link
                href="/forgot-password"
                className="text-[11px] text-muted-foreground transition hover:text-foreground"
              >
                Forgot password?
              </Link>
            </div> : null}

            {error ? (
              <div role="alert" className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-[11px] leading-relaxed text-danger">
                {error}
              </div>
            ) : null}

            <Button
              type="submit"
              variant="primary"
              size="md"
              className="w-full"
              disabled={busy}
            >
              {busy ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {isRegister ? "Create account" : "Sign in"}
              {!busy ? <ArrowRight className="size-3.5" /> : null}
            </Button>
          </form>

          <p className="mt-5 rounded-lg border border-border bg-surface-subtle px-3 py-2.5 text-center text-[10px] leading-relaxed text-muted-foreground">
            {isRegister ? "Already have an account? " : "New to OneOne Labs? "}
            <Link href={isRegister ? "/login" : "/register"} className="font-medium text-foreground hover:underline">
              {isRegister ? "Sign in" : "Create an account"}
            </Link>
          </p>
        </div>
      </main>
    </div>
  );
}
