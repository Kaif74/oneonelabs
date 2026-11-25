"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  CheckCircle2,
  KeyRound,
  Loader2,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";

import { BrandMark } from "@/components/common/agent-avatar";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Field, Input } from "@/components/ui/input";
import { ApiError, request } from "@/lib/oneone-api";

interface SetupWorkspace {
  id: string;
  name: string;
  slug: string;
  role: string;
}

interface SetupStatus {
  administrator_configured: boolean;
  administrator_is_current_user: boolean;
  code_pending_for_current_user: boolean;
  code_expires_at: string | null;
  workspaces: SetupWorkspace[];
  next_steps: string[];
}

interface ClaimResponse {
  ok: boolean;
  administrator: {
    user_id: string;
    claimed_at: string | null;
  };
  next_steps: string[];
}

export function SetupView({
  user,
  workspaces,
  currentWorkspaceId,
}: {
  user: { id: string; email: string; name: string };
  workspaces: SetupWorkspace[];
  currentWorkspaceId: string;
}) {
  const router = useRouter();
  const [status, setStatus] = React.useState<SetupStatus | null>(null);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const [code, setCode] = React.useState("");
  const [workspaceId, setWorkspaceId] = React.useState(currentWorkspaceId);
  const [busy, setBusy] = React.useState(false);
  const [submitError, setSubmitError] = React.useState<string | null>(null);
  const [claimed, setClaimed] = React.useState<ClaimResponse | null>(null);

  React.useEffect(() => {
    let active = true;
    request<SetupStatus>("/installation/setup")
      .then((value) => {
        if (!active) return;
        setStatus(value);
        setLoadError(null);
      })
      .catch((error: unknown) => {
        if (!active) return;
        setLoadError(
          error instanceof Error ? error.message : "Could not load setup status"
        );
      });
    return () => {
      active = false;
    };
  }, []);

  const owned = workspaces.filter((workspace) => workspace.role === "owner");
  const selectable = status?.workspaces ?? owned;
  const activeWorkspaceId = selectable.some(
    (workspace) => workspace.id === workspaceId
  )
    ? workspaceId
    : selectable[0]?.id ?? "";

  const isAdministrator =
    claimed !== null ||
    Boolean(status?.administrator_configured && status.administrator_is_current_user);
  const configuredForAnother =
    claimed === null &&
    Boolean(status?.administrator_configured) &&
    !status?.administrator_is_current_user;
  const nextSteps = claimed?.next_steps ?? status?.next_steps ?? [];

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !activeWorkspaceId) return;
    setBusy(true);
    setSubmitError(null);
    try {
      const result = await request<ClaimResponse>("/installation/setup/claim", {
        method: "POST",
        body: { code: code.trim(), workspace_id: activeWorkspaceId },
      });
      setClaimed(result);
      setCode("");
      setStatus((current) =>
        current
          ? {
              ...current,
              administrator_configured: true,
              administrator_is_current_user: true,
              code_pending_for_current_user: false,
              code_expires_at: null,
            }
          : current
      );
      router.refresh();
    } catch (error) {
      setSubmitError(
        error instanceof ApiError
          ? error.message
          : "Could not claim the setup code. Try again."
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="min-h-dvh bg-background">
      <header className="border-b border-border">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-4 px-5 py-4 sm:px-8">
          <Link href="/" className="flex items-center gap-2">
            <BrandMark className="size-7" />
            <span className="text-sm font-semibold tracking-[-0.02em]">
              OneOne
              <span className="ml-1 font-normal text-muted-foreground">Labs</span>
            </span>
          </Link>
          <span className="text-[11px] text-muted-foreground">
            Installation setup
          </span>
        </div>
      </header>

      <main className="mx-auto w-full max-w-3xl px-5 py-10 sm:px-8">
        <div className="mb-6">
          <div className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-1 text-[10px] font-medium text-muted-foreground">
            <ShieldCheck className="size-3 text-[#6d4aff]" />
            First-owner designation
          </div>
          <h1 className="mt-3 text-[26px] font-semibold tracking-[-0.04em]">
            Designate the installation administrator
          </h1>
          <p className="mt-2 max-w-2xl text-[13px] leading-relaxed text-muted-foreground">
            A host operator issues a one-time code for your account after migrations.
            Claiming it binds installation-wide license administration to your immutable
            user id. A public signup or workspace role never grants this authority on its
            own.
          </p>
        </div>

        {loadError ? (
          <div
            role="alert"
            className="mb-4 flex items-start gap-2 rounded-lg border border-danger/20 bg-danger-soft px-3 py-2.5 text-[12px] text-danger"
          >
            <TriangleAlert className="mt-0.5 size-4 shrink-0" />
            <span>{loadError}</span>
          </div>
        ) : null}

        {isAdministrator ? (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>Installation administrator configured</CardTitle>
                <CardDescription>
                  This installation now trusts your account for license activation,
                  renewal, and installation-identity rotation.
                </CardDescription>
              </div>
              <CheckCircle2 className="size-5 text-success" />
            </CardHeader>
            <CardContent className="space-y-5">
              <div className="rounded-lg border border-success/25 bg-success-soft px-4 py-3">
                <div className="text-[12px] font-medium text-success">
                  Bound account
                </div>
                <div className="mt-1 text-[13px] text-foreground">{user.email}</div>
                <div className="mt-0.5 font-mono text-[10px] text-muted-foreground">
                  {user.id}
                </div>
              </div>
              <div>
                <div className="text-[12px] font-medium">Next steps</div>
                <ol className="mt-2 space-y-2">
                  {nextSteps.map((step, index) => (
                    <li key={step} className="flex items-start gap-2.5 text-[12px] leading-relaxed text-muted-foreground">
                      <span className="mt-0.5 grid size-5 shrink-0 place-items-center rounded-full bg-surface-strong text-[10px] font-semibold text-foreground">
                        {index + 1}
                      </span>
                      <span>{step}</span>
                    </li>
                  ))}
                </ol>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-border pt-4">
                <Button asChild variant="primary" size="md">
                  <Link href="/">
                    Open workspace
                    <ArrowRight className="size-3.5" />
                  </Link>
                </Button>
                <Button asChild variant="secondary" size="md">
                  <Link href="/settings">Workspace settings</Link>
                </Button>
              </div>
            </CardContent>
          </Card>
        ) : configuredForAnother ? (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>Setup is already complete</CardTitle>
                <CardDescription>
                  A different account is bound as the installation administrator.
                </CardDescription>
              </div>
              <ShieldCheck className="size-5 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-4">
              <p className="text-[12px] leading-relaxed text-muted-foreground">
                Only the bound account can activate, renew, or rotate this
                installation&apos;s identity. If that account is lost, a host operator
                with trusted access can issue a replacement setup code after clearing
                the binding. Restoring a backup preserves the binding and invalidates
                outstanding setup codes.
              </p>
              <Button asChild variant="secondary" size="md">
                <Link href="/">Return to workspace</Link>
              </Button>
            </CardContent>
          </Card>
        ) : (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>Claim your setup code</CardTitle>
                <CardDescription>
                  Signed in as {user.email}. The code is submitted in the request body,
                  never in the URL.
                </CardDescription>
              </div>
              <KeyRound className="size-5 text-muted-foreground" />
            </CardHeader>
            <CardContent>
              <form className="space-y-4" onSubmit={handleSubmit}>
                <Field label="Bound account">
                  <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2.5">
                    <div className="text-[13px] font-medium">{user.name}</div>
                    <div className="mt-0.5 text-[11px] text-muted-foreground">
                      {user.email}
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] text-subtle-foreground">
                      {user.id}
                    </div>
                  </div>
                </Field>

                {selectable.length === 0 ? (
                  <div className="flex items-start gap-2 rounded-lg border border-warning/25 bg-warning-soft px-3 py-2.5 text-[12px] text-warning">
                    <TriangleAlert className="mt-0.5 size-4 shrink-0" />
                    <span>
                      This account does not own a workspace. Create a workspace or ask a
                      workspace owner to transfer ownership before claiming setup.
                    </span>
                  </div>
                ) : (
                  <Field
                    label="Workspace you own"
                    description="A successful claim opens this workspace and grants installation-wide license administration."
                  >
                    <select
                      value={activeWorkspaceId}
                      onChange={(event) => setWorkspaceId(event.target.value)}
                      className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-[13px] text-foreground outline-none transition focus:border-border-strong focus:ring-2 focus:ring-[#e9e8e3]"
                      required
                    >
                      {selectable.map((workspace) => (
                        <option key={workspace.id} value={workspace.id}>
                          {workspace.name} ({workspace.slug})
                        </option>
                      ))}
                    </select>
                  </Field>
                )}

                <Field
                  label="One-time setup code"
                  description={
                    status?.code_pending_for_current_user
                      ? "A code is pending for this account. It is shown once by the host operator command."
                      : "Ask the host operator to run the setup-code command for this account."
                  }
                >
                  <Input
                    type="password"
                    value={code}
                    onChange={(event) => setCode(event.target.value)}
                    placeholder="oneone_setup_..."
                    autoComplete="one-time-code"
                    spellCheck={false}
                    autoCapitalize="none"
                    minLength={8}
                    maxLength={256}
                    required
                  />
                </Field>

                {submitError ? (
                  <div
                    role="alert"
                    className="rounded-lg border border-danger/20 bg-danger-soft px-3 py-2 text-[11px] leading-relaxed text-danger"
                  >
                    {submitError}
                  </div>
                ) : null}

                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-4">
                  <p className="max-w-md text-[10px] leading-relaxed text-subtle-foreground">
                    The code is stored only as a digest and expires. Reissuing a code
                    invalidates the previous one. Concurrent submissions can produce
                    only one winner.
                  </p>
                  <Button
                    type="submit"
                    variant="primary"
                    size="md"
                    disabled={busy || selectable.length === 0 || code.trim().length < 8}
                  >
                    {busy ? <Loader2 className="size-3.5 animate-spin" /> : null}
                    Claim setup
                    {!busy ? <ArrowRight className="size-3.5" /> : null}
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>
        )}
      </main>
    </div>
  );
}
