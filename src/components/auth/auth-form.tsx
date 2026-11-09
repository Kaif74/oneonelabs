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
import { Grid } from "@astryxdesign/core/Grid";
import { HStack } from "@astryxdesign/core/HStack";
import { VStack } from "@astryxdesign/core/VStack";
import { BrandMark } from "@/components/common/agent-avatar";
import { login, register } from "@/lib/oneone-auth";

export function AuthForm({ mode = "login" }: { mode?: "login" | "register" }) {
  const isRegister = mode === "register";
  const router = useRouter();
  const [name, setName] = React.useState("");
  const [workspaceName, setWorkspaceName] = React.useState("");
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
    if (!email.trim() || !password) {
      setError("Enter your email and password.");
      return;
    }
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
    <Grid className="min-h-dvh lg:grid-cols-2">
      <aside className="relative hidden overflow-hidden border-r border-border bg-background p-10 lg:flex lg:flex-col">
        <VStack className="dot-grid absolute inset-0 opacity-60" />
        <HStack className="relative flex items-center gap-2">
          <BrandMark className="size-7" />
          <Text type="inherit" className="text-sm font-semibold tracking-tight">
            OneOne<Text type="inherit" className="ml-1 font-normal text-muted-foreground">Labs</Text>
          </Text>
        </HStack>

        <VStack className="relative my-auto max-w-md">
          <HStack className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface/70 px-2.5 py-1 text-xs font-medium text-muted-foreground backdrop-blur">
            <Sparkles className="size-3 text-accent" />
            Open-source voice infrastructure
          </HStack>
          <Heading level={2} className="mt-4 max-w-md">
            Build voice agents that sound human and stay yours.
          </Heading>
          <Text type="supporting" as="p" className="mt-3 max-w-md">
            Design, test, and deploy Pipecat agents with a fully open-source pipeline.
            Bring your own model keys when you want them — never because you have to.
          </Text>

          <VStack className="mt-7 grid gap-2.5">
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
                  <HStack className="flex items-start gap-3">
                    <Text type="inherit" className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-lg bg-surface-strong text-foreground">
                      <Icon className="size-3.5" />
                    </Text>
                    <VStack>
                      <Text type="label">{item.title}</Text>
                      <Text type="supporting" as="p" className="mt-0.5">
                        {item.body}
                      </Text>
                    </VStack>
                  </HStack>
                </Card>
              );
            })}
          </VStack>
        </VStack>

        <HStack className="relative flex items-center gap-2 text-xs text-muted-foreground">
          <Check className="size-3 text-success" />
          SQLite for local development · PostgreSQL + pgvector in production
        </HStack>
      </aside>

      <main className="flex min-h-dvh items-center justify-center px-5 py-10 sm:px-10">
        <VStack className="w-full max-w-sm">
          <HStack className="mb-7 flex items-center gap-2 lg:hidden">
            <BrandMark />
            <Text type="inherit" className="text-sm font-semibold tracking-tight">
              OneOne<Text type="inherit" className="ml-1 font-normal text-muted-foreground">Labs</Text>
            </Text>
          </HStack>

          <Heading level={1}>{isRegister ? "Create your account" : "Welcome back"}</Heading>
          <Text type="supporting" as="p" className="mt-1">
            {isRegister ? "Start building agents in your own workspace." : "Sign in to your workspace."}
          </Text>

          <form className="mt-5 space-y-3.5" onSubmit={handleSubmit}>
            {isRegister ? (
              <>
                <TextInput label="Full name" value={name} onChange={setName} autoComplete="name" isRequired width="100%" />
                <TextInput label="Workspace name" value={workspaceName} onChange={setWorkspaceName} autoComplete="organization" isRequired width="100%" />
              </>
            ) : null}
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
              autoComplete={isRegister ? "new-password" : "current-password"}
              description={isRegister ? "Use 12–200 characters and at least three of: lowercase, uppercase, numbers, symbols." : undefined}
              width="100%"
            />

            {!isRegister ? <HStack className="flex justify-end">
              <Link
                href="/forgot-password"
                className="text-xs text-muted-foreground transition hover:text-foreground"
              >
                Forgot password?
              </Link>
            </HStack> : null}

            {error ? (
              <VStack role="alert" className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-xs leading-relaxed text-danger">
                {error}
              </VStack>
            ) : null}

            <Button
              type="submit"
              label={isRegister ? "Create account" : "Sign in"}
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
            {isRegister ? "Already have an account? " : "New to OneOne Labs? "}
            <Link href={isRegister ? "/login" : "/register"} className="text-foreground hover:underline">
              {isRegister ? "Sign in" : "Create an account"}
            </Link>
          </Text>
        </VStack>
      </main>
    </Grid>
  );
}
