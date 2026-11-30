"use client";

import * as React from "react";
import Link from "next/link";
import {
  CheckCircle2,
  Circle,
  ExternalLink,
  Loader2,
  Phone,
  RefreshCw,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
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

interface WizardUser {
  id: string;
  email: string;
  name: string;
}

interface WizardStep {
  key: string;
  title: string;
  state: "complete" | "action" | "blocked";
  detail: string;
  data: Record<string, unknown>;
}

interface WizardNumber {
  id: string;
  number: string;
  label: string;
  status: string;
  agent_id: string | null;
  verified: boolean;
  carrier_status: string | null;
}

interface ObservedCall {
  call_id: string;
  from_number: string;
  to_number: string;
  started_at: string | null;
  duration_sec: number;
  status: string;
  outcome: string;
  runtime_session_id: string;
  release_id: string | null;
  succeeded: boolean;
}

interface WizardStatus {
  administrator_configured: boolean;
  administrator_is_current_user: boolean;
  completed: boolean;
  next_step: string | null;
  steps: WizardStep[];
  https: {
    configured: boolean;
    origin: string | null;
    secure_cookies: boolean;
    cors_origins: string[];
    allowed_hosts: string[];
    telephony_base: string | null;
    issues: string[];
    reachability: string;
  };
  license: {
    admitted: boolean;
    status: string;
    reason: string;
    message: string;
    mode: string;
    expires_at: string | null;
  };
  providers_release: {
    published_release_id?: string | null;
    published_release_label?: string | null;
    published_at?: string | null;
    readiness?: { ready: boolean; code: string | null; detail: string | null };
    llm?: { id: string | null; model: string | null; status: string | null } | null;
    speech?: { id: string | null; model: string | null; voice: string | null; status: string | null } | null;
  };
  number_call: {
    numbers: WizardNumber[];
    selected_number_id: string | null;
    observed?: ObservedCall | null;
  };
  agents: { id: string; name: string; status: string; published_release_id: string | null }[];
  selected_agent_id: string | null;
}

interface ReachabilityResult {
  target: string;
  url: string | null;
  reachable: boolean;
  status_code?: number;
  detail: string;
}

const stateIcon = (state: WizardStep["state"]) => {
  if (state === "complete") return <CheckCircle2 className="size-5 text-success" />;
  if (state === "blocked") return <TriangleAlert className="size-5 text-warning" />;
  return <Circle className="size-5 text-muted-foreground" />;
};

const stateBadge = (state: WizardStep["state"]) => {
  if (state === "complete") return "complete";
  if (state === "blocked") return "needs attention";
  return "action needed";
};

function errorDetail(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : error instanceof Error
      ? error.message
      : "Something went wrong.";
}

export function InstallationWizard({ user }: { user: WizardUser }) {
  const [status, setStatus] = React.useState<WizardStatus | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [agentId, setAgentId] = React.useState<string>("");
  const [numberId, setNumberId] = React.useState<string>("");
  const [token, setToken] = React.useState("");
  const [busy, setBusy] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [reachability, setReachability] = React.useState<ReachabilityResult[] | null>(null);
  const [confirmReplace, setConfirmReplace] = React.useState(false);

  const load = React.useCallback(async () => {
    const query = new URLSearchParams();
    if (agentId) query.set("agent_id", agentId);
    if (numberId) query.set("number_id", numberId);
    const suffix = query.toString() ? `?${query.toString()}` : "";
    const value = await request<WizardStatus>(`/installation/wizard${suffix}`);
    setStatus(value);
    if (value.selected_agent_id && !agentId) setAgentId(value.selected_agent_id);
    if (value.number_call.selected_number_id && !numberId) {
      setNumberId(value.number_call.selected_number_id);
    }
  }, [agentId, numberId]);

  React.useEffect(() => {
    let active = true;
    setLoading(true);
    load()
      .then(() => {
        if (!active) return;
        setError(null);
      })
      .catch((cause: unknown) => {
        if (!active) return;
        setError(errorDetail(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
    // Re-run when the operator changes the selected agent or number.
  }, [load]);

  async function run(action: string, task: () => Promise<void>) {
    setBusy(action);
    setNotice(null);
    try {
      await task();
    } catch (cause) {
      setNotice(errorDetail(cause));
    } finally {
      setBusy(null);
    }
  }

  async function checkReachability() {
    await run("reachability", async () => {
      const value = await request<{ results: ReachabilityResult[] }>(
        "/installation/wizard/https-check",
        { method: "POST" }
      );
      setReachability(value.results);
    });
  }

  async function activate() {
    if (!token.trim()) return;
    await run("activate", async () => {
      await request("/license/activate", { method: "POST", body: { token: token.trim() } });
      setToken("");
      await load();
      setNotice("Pass activated.");
    });
  }

  async function publish() {
    if (!agentId) return;
    await run("publish", async () => {
      await request(`/agents/${encodeURIComponent(agentId)}/publish`, {
        method: "POST",
        body: { label: "Installation wizard" },
      });
      await load();
      setNotice("Release published.");
    });
  }

  async function routeNumber() {
    if (!agentId || !numberId) return;
    await run("route", async () => {
      await request("/installation/wizard/route", {
        method: "POST",
        body: { number_id: numberId, agent_id: agentId, confirm: confirmReplace },
      });
      setConfirmReplace(false);
      await load();
      setNotice("Number routed. Call it from your phone to finish.");
    });
  }

  if (loading && !status) {
    return (
      <Card>
        <CardContent className="flex items-center gap-2 py-6 text-[12px] text-muted-foreground">
          <Loader2 className="size-4 animate-spin" /> Loading installation state…
        </CardContent>
      </Card>
    );
  }

  if (error && !status) {
    return (
      <Card>
        <CardContent className="py-6 text-[12px] text-danger">{error}</CardContent>
      </Card>
    );
  }

  if (!status) return null;

  const selectedNumber = status.number_call.numbers.find((item) => item.id === numberId) ?? null;
  const selectedAgent = status.agents.find((item) => item.id === agentId) ?? null;
  const replacePending =
    selectedNumber?.agent_id != null &&
    selectedNumber.agent_id !== agentId &&
    !confirmReplace;

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader>
          <div>
            <CardTitle>Deployment administrator</CardTitle>
            <CardDescription>
              Bound to your immutable user id. Public signup and workspace roles never grant
              this authority.
            </CardDescription>
          </div>
          {status.completed ? (
            <Badge variant="success" dot>
              Installation verified
            </Badge>
          ) : (
            <Badge variant="warning" dot>
              {status.next_step ? `Next: ${status.next_step.replace("_", " ")}` : "In progress"}
            </Badge>
          )}
        </CardHeader>
        <CardContent>
          <div className="rounded-lg border border-success/25 bg-success-soft px-4 py-3">
            <div className="text-[12px] font-medium text-success">Bound account</div>
            <div className="mt-1 text-[13px] text-foreground">{user.email}</div>
            <div className="mt-0.5 font-mono text-[10px] text-muted-foreground">{user.id}</div>
          </div>
        </CardContent>
      </Card>

      {notice ? (
        <div
          role="alert"
          className="rounded-lg border border-warning/25 bg-warning-soft px-3 py-2 text-[11px] leading-relaxed text-warning"
        >
          {notice}
        </div>
      ) : null}

      {status.steps.map((step, index) => (
        <Card key={step.key}>
          <CardHeader>
            <div className="flex items-start gap-3">
              <span className="mt-0.5 grid size-6 place-items-center rounded-full bg-surface-strong text-[11px] font-semibold text-foreground">
                {index + 1}
              </span>
              <div>
                <CardTitle>{step.title}</CardTitle>
                <CardDescription>{step.detail}</CardDescription>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-[10px] uppercase tracking-wide text-muted-foreground">
                {stateBadge(step.state)}
              </span>
              {stateIcon(step.state)}
            </div>
          </CardHeader>

          {step.key === "https_license" ? (
            <CardContent className="space-y-4">
              <div className="grid gap-2 text-[12px] sm:grid-cols-2">
                <Detail label="Public origin" value={status.https.origin ?? "Not configured"} />
                <Detail
                  label="Telephony base"
                  value={status.https.telephony_base ?? "Not configured"}
                />
                <Detail
                  label="Secure cookies"
                  value={status.https.secure_cookies ? "Enabled" : "Disabled"}
                />
                <Detail
                  label="Allowed hosts"
                  value={status.https.allowed_hosts.join(", ") || "Any"}
                />
                <Detail label="License status" value={status.license.status} />
                <Detail
                  label="New calls admitted"
                  value={status.license.admitted ? "Yes" : "No"}
                />
              </div>
              {status.https.issues.length ? (
                <ul className="space-y-1 rounded-lg border border-warning/25 bg-warning-soft px-3 py-2 text-[11px] leading-relaxed text-warning">
                  {status.https.issues.map((issue) => (
                    <li key={issue}>{issue}</li>
                  ))}
                </ul>
              ) : null}
              {!status.license.admitted ? (
                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  {status.license.message ||
                    "Activate or renew a pass so new calls are admitted."}
                </p>
              ) : null}
              <div className="flex flex-wrap items-end gap-2 border-t border-border pt-3">
                <Field label="Activation token" className="min-w-[260px] flex-1">
                  <Input
                    type="password"
                    value={token}
                    onChange={(event) => setToken(event.target.value)}
                    placeholder="oneone_act_..."
                    autoComplete="off"
                    spellCheck={false}
                  />
                </Field>
                <Button
                  type="button"
                  variant="primary"
                  size="md"
                  onClick={() => void activate()}
                  disabled={busy !== null || token.trim().length < 8}
                >
                  {busy === "activate" ? <Loader2 className="size-3.5 animate-spin" /> : null}
                  Activate pass
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  size="md"
                  onClick={() => void checkReachability()}
                  disabled={busy !== null}
                >
                  {busy === "reachability" ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="size-3.5" />
                  )}
                  Check public reachability
                </Button>
              </div>
              {reachability ? (
                <ul className="space-y-1 text-[11px]">
                  {reachability.map((item) => (
                    <li key={item.target} className="flex items-center gap-2">
                      {item.reachable ? (
                        <CheckCircle2 className="size-3.5 text-success" />
                      ) : (
                        <TriangleAlert className="size-3.5 text-warning" />
                      )}
                      <span className="font-medium">{item.target}</span>
                      <span className="text-muted-foreground">
                        {item.url ?? "not configured"} — {item.detail}
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-[10px] leading-relaxed text-subtle-foreground">
                  Reachability is checked from the server and is separate from whether the
                  configuration itself is valid.
                </p>
              )}
            </CardContent>
          ) : null}

          {step.key === "providers_release" ? (
            <CardContent className="space-y-4">
              <Field label="Agent" description="The published release that will take the call.">
                <select
                  value={agentId}
                  onChange={(event) => setAgentId(event.target.value)}
                  className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-[13px] text-foreground outline-none transition focus:border-border-strong focus:ring-2 focus:ring-[#e9e8e3]"
                >
                  {status.agents.map((agent) => (
                    <option key={agent.id} value={agent.id}>
                      {agent.name}
                      {agent.published_release_id ? " (published)" : " (draft)"}
                    </option>
                  ))}
                </select>
              </Field>
              <div className="grid gap-2 text-[12px] sm:grid-cols-2">
                <Detail
                  label="Published release"
                  value={
                    status.providers_release.published_release_id
                      ? status.providers_release.published_at ?? "Published"
                      : "Not published"
                  }
                />
                <Detail
                  label="Published readiness"
                  value={
                    status.providers_release.readiness?.ready
                      ? "Ready"
                      : status.providers_release.readiness?.detail ?? "Not checked"
                  }
                />
                <Detail
                  label="LLM"
                  value={
                    status.providers_release.llm?.id
                      ? `${status.providers_release.llm.model ?? "model"} (${status.providers_release.llm.status ?? "unknown"})`
                      : "Not assigned"
                  }
                />
                <Detail
                  label="Speech"
                  value={
                    status.providers_release.speech?.id
                      ? `${status.providers_release.speech.model ?? "model"} · ${
                          status.providers_release.speech.voice ?? "voice"
                        } (${status.providers_release.speech.status ?? "unknown"})`
                      : "Not assigned"
                  }
                />
              </div>
              <p className="text-[10px] leading-relaxed text-subtle-foreground">
                Bound connections and models are pinned when you publish. A ready preview of
                the draft is not enough; this step checks the release that takes the call.
              </p>
              <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
                <Button
                  type="button"
                  variant="primary"
                  size="md"
                  onClick={() => void publish()}
                  disabled={busy !== null || !agentId}
                >
                  {busy === "publish" ? <Loader2 className="size-3.5 animate-spin" /> : null}
                  Publish {selectedAgent?.name ?? "agent"}
                </Button>
                <Button asChild variant="secondary" size="md">
                  <Link href="/settings">
                    Open AI connections
                    <ExternalLink className="size-3.5" />
                  </Link>
                </Button>
              </div>
            </CardContent>
          ) : null}

          {step.key === "number_call" ? (
            <CardContent className="space-y-4">
              <Field
                label="Twilio number"
                description="Only carrier-verified numbers can route calls."
              >
                <select
                  value={numberId}
                  onChange={(event) => {
                    setNumberId(event.target.value);
                    setConfirmReplace(false);
                  }}
                  className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-[13px] text-foreground outline-none transition focus:border-border-strong focus:ring-2 focus:ring-[#e9e8e3]"
                >
                  {status.number_call.numbers.map((number) => (
                    <option key={number.id} value={number.id}>
                      {number.number} — {number.label}
                      {number.verified ? "" : " (unverified)"}
                    </option>
                  ))}
                </select>
              </Field>
              {selectedNumber ? (
                <div className="grid gap-2 text-[12px] sm:grid-cols-2">
                  <Detail
                    label="Carrier verification"
                    value={
                      selectedNumber.verified
                        ? "Verified"
                        : `Not verified${selectedNumber.carrier_status ? ` (${selectedNumber.carrier_status})` : ""}`
                    }
                  />
                  <Detail
                    label="Routed agent"
                    value={
                      selectedNumber.agent_id === agentId
                        ? selectedAgent?.name ?? "Selected agent"
                        : selectedNumber.agent_id
                          ? "Another agent"
                          : "Not routed"
                    }
                  />
                </div>
              ) : null}
              {replacePending ? (
                <label className="flex items-start gap-2 rounded-lg border border-warning/25 bg-warning-soft px-3 py-2 text-[11px] leading-relaxed text-warning">
                  <input
                    type="checkbox"
                    checked={confirmReplace}
                    onChange={(event) => setConfirmReplace(event.target.checked)}
                    className="mt-0.5"
                  />
                  This number is already routed to another agent. Confirm replacing the live
                  route.
                </label>
              ) : null}
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="primary"
                  size="md"
                  onClick={() => void routeNumber()}
                  disabled={
                    busy !== null ||
                    !agentId ||
                    !numberId ||
                    !selectedNumber?.verified ||
                    (replacePending && !confirmReplace)
                  }
                >
                  {busy === "route" ? <Loader2 className="size-3.5 animate-spin" /> : null}
                  Route number to agent
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  size="md"
                  onClick={() => void run("refresh", load)}
                  disabled={busy !== null}
                >
                  {busy === "refresh" ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="size-3.5" />
                  )}
                  Check for the call
                </Button>
              </div>
              {status.number_call.observed ? (
                <div className="rounded-lg border border-border bg-surface-subtle px-4 py-3">
                  <div className="flex items-center gap-2 text-[12px] font-medium">
                    <Phone className="size-3.5" />
                    Observed inbound call
                    <Badge
                      variant={status.number_call.observed.succeeded ? "success" : "warning"}
                      dot
                    >
                      {status.number_call.observed.succeeded ? "Answered" : "Failed"}
                    </Badge>
                  </div>
                  <div className="mt-2 grid gap-1 text-[11px] text-muted-foreground sm:grid-cols-2">
                    <span>From {status.number_call.observed.from_number || "unknown"}</span>
                    <span>To {status.number_call.observed.to_number || "unknown"}</span>
                    <span>Status {status.number_call.observed.status}</span>
                    <span>{status.number_call.observed.duration_sec}s</span>
                    <span className="sm:col-span-2">
                      Release {status.number_call.observed.release_id ?? "unknown"}
                    </span>
                    {!status.number_call.observed.succeeded ? (
                      <span className="sm:col-span-2 text-warning">
                        {status.number_call.observed.outcome}
                      </span>
                    ) : null}
                  </div>
                </div>
              ) : selectedNumber ? (
                <p className="text-[11px] leading-relaxed text-muted-foreground">
                  Call <span className="font-medium text-foreground">{selectedNumber.number}</span>{" "}
                  from your phone. A manual call-history entry or a call to another number does
                  not complete this step.
                </p>
              ) : null}
            </CardContent>
          ) : null}
        </Card>
      ))}

      <div className="flex flex-wrap items-center gap-2">
        <Button asChild variant="primary" size="md">
          <Link href="/">
            Open workspace
            <ShieldCheck className="size-3.5" />
          </Link>
        </Button>
        <Button asChild variant="secondary" size="md">
          <Link href="/settings">Workspace settings</Link>
        </Button>
      </div>
    </div>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2">
      <div className="text-[10px] uppercase tracking-wide text-subtle-foreground">{label}</div>
      <div className="mt-0.5 text-[12px] text-foreground">{value}</div>
    </div>
  );
}