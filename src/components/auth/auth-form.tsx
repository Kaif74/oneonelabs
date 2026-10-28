"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  Check,
  Loader2,
  Lock,
  Mail,
  ShieldCheck,
  Sparkles,
  User,
  Building2,
  Zap,
} from "lucide-react";
import { toast } from "sonner";
import { BrandMark } from "@/components/common/agent-avatar";
import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/input";
import { login, register } from "@/lib/oneone-auth";
import { cn } from "@/lib/utils";

type Mode = "login" | "register";

const demoAccounts = [
  {
    label: "Owner demo",
    description: "Inni · full workspace",
    email: "inni@oneonelabs.dev",
    password: "oneone-demo",
  },
  {
    label: "Viewer demo",
    description: "Ravi · read-only",
    email: "viewer@oneonelabs.dev",
    password: "oneone-demo",
  },
  {
    label: "Acme owner",
    description: "Maya · empty workspace",
    email: "maya@acme.com",
    password: "oneone-demo",
  },
];

export function AuthForm({ initialMode = "login" }: { initialMode?: Mode }) {
  const router = useRouter();
  const [mode, setMode] = React.useState<Mode>(initialMode);
  const [email, setEmail] = React.useState("");
  const [password, setPassword] = React.useState("");
  const [name, setName] = React.useState("");
  const [workspaceName, setWorkspaceName] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [demoBusy, setDemoBusy] = React.useState<string | null>(null);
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
      if (mode === "login") {
        await login(email.trim(), password);
        toast.success("Welcome back");
      } else {
        await register({
          email: email.trim(),
          password,
          name: name.trim(),
          workspaceName: workspaceName.trim(),
        });
        toast.success("Workspace created");
      }
      finish();
    } catch (caught) {
      const message =
        caught instanceof Error ? caught.message : "Could not reach the OneOne API";
      setError(message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDemo(account: (typeof demoAccounts)[number]) {
    if (demoBusy || busy) return;
    setDemoBusy(account.email);
    setError(null);
    try {
      await login(account.email, account.password);
      toast.success(`Signed in as ${account.label.toLowerCase()}`);
      finish();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Demo login failed");
    } finally {
      setDemoBusy(null);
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
                body: "Web, phone, WhatsApp, SMS, and Slack share the same agent and knowledge.",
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

          <div className="inline-flex rounded-lg border border-border bg-surface-subtle p-0.5">
            {(["login", "register"] as const).map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => {
                  setMode(item);
                  setError(null);
                }}
                className={cn(
                  "rounded-[7px] px-3 py-1.5 text-[11px] font-medium transition",
                  mode === item
                    ? "bg-surface text-foreground shadow-[0_1px_2px_rgba(20,20,19,0.06)]"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                {item === "login" ? "Sign in" : "Create account"}
              </button>
            ))}
          </div>

          <h2 className="mt-5 text-[22px] font-semibold tracking-[-0.03em]">
            {mode === "login" ? "Welcome back" : "Start a new workspace"}
          </h2>
          <p className="mt-1 text-[12px] text-muted-foreground">
            {mode === "login"
              ? "Sign in to your workspace, or use a demo account below."
              : "Create an owner account and an isolated workspace in one step."}
          </p>

          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            {mode === "register" ? (
              <>
                <Field label="Your name">
                  <div className="relative">
                    <User className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                    <Input
                      value={name}
                      onChange={(event) => setName(event.target.value)}
                      placeholder="Maya Chen"
                      className="pl-9"
                      required
                      autoComplete="name"
                    />
                  </div>
                </Field>
                <Field label="Workspace name">
                  <div className="relative">
                    <Building2 className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                    <Input
                      value={workspaceName}
                      onChange={(event) => setWorkspaceName(event.target.value)}
                      placeholder="Acme Support"
                      className="pl-9"
                      required
                    />
                  </div>
                </Field>
              </>
            ) : null}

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

            <Field
              label="Password"
              hint={mode === "register" ? "8+ characters" : undefined}
            >
              <div className="relative">
                <Lock className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-subtle-foreground" />
                <Input
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="••••••••••"
                  className="pl-9"
                  required
                  minLength={mode === "register" ? 8 : 1}
                  autoComplete={mode === "login" ? "current-password" : "new-password"}
                />
              </div>
            </Field>

            {error ? (
              <div className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-[11px] leading-relaxed text-danger">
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
              {mode === "login" ? "Sign in" : "Create workspace"}
              {!busy ? <ArrowRight className="size-3.5" /> : null}
            </Button>
          </form>

          <div className="my-5 flex items-center gap-3">
            <div className="h-px flex-1 bg-border" />
            <span className="text-[10px] uppercase tracking-[0.08em] text-subtle-foreground">
              Demo accounts
            </span>
            <div className="h-px flex-1 bg-border" />
          </div>

          <div className="grid gap-1.5">
            {demoAccounts.map((account) => (
              <button
                key={account.email}
                type="button"
                disabled={demoBusy !== null || busy}
                onClick={() => void handleDemo(account)}
                className="flex items-center gap-3 rounded-lg border border-border bg-surface px-3 py-2 text-left transition hover:border-border-strong hover:bg-surface-subtle disabled:opacity-60"
              >
                <span className="grid size-7 shrink-0 place-items-center rounded-md bg-surface-strong text-[10px] font-semibold text-muted-foreground">
                  {account.label.slice(0, 2).toUpperCase()}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-[11px] font-medium">{account.label}</span>
                  <span className="block text-[10px] text-muted-foreground">
                    {account.description}
                  </span>
                </span>
                {demoBusy === account.email ? (
                  <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
                ) : (
                  <ArrowRight className="size-3.5 text-subtle-foreground" />
                )}
              </button>
            ))}
          </div>

          <p className="mt-5 text-center text-[10px] leading-relaxed text-subtle-foreground">
            Demo passwords are <span className="font-mono text-muted-foreground">oneone-demo</span>.
            Sessions are stored in an HttpOnly cookie and hashed in the database.
          </p>
        </div>
      </main>
    </div>
  );
}
