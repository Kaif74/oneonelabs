"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  listAgentReleases,
  onAgentReleasePublished,
  publishAgentRelease,
  useAgentPublishing,
  type PublishedRelease,
} from "@/lib/agent-publication";

type ReleaseHistory =
  | { agentId: string; status: "loading" }
  | { agentId: string; status: "ready"; releases: PublishedRelease[] }
  | { agentId: string; status: "error"; detail: string };

export function PublicationPanel({ agentId }: { agentId: string }) {
  const [history, setHistory] = React.useState<ReleaseHistory>({ agentId, status: "loading" });
  const publishing = useAgentPublishing(agentId);
  const [publishError, setPublishError] = React.useState("");
  const refreshId = React.useRef(0);
  const refresh = React.useCallback(async () => {
    const id = ++refreshId.current;
    setHistory({ agentId, status: "loading" });
    try {
      const releases = await listAgentReleases(agentId);
      if (id === refreshId.current) setHistory({ agentId, status: "ready", releases });
    } catch (cause) {
      if (id === refreshId.current) {
        const detail = cause instanceof Error ? cause.message : "Check the API connection.";
        setHistory({ agentId, status: "error", detail });
      }
    }
  }, [agentId]);
  React.useEffect(() => {
    const unsubscribe = onAgentReleasePublished(agentId, () => {
      setPublishError("");
      void refresh();
    });
    void refresh();
    return () => {
      unsubscribe();
      ++refreshId.current;
    };
  }, [agentId, refresh]);

  async function publish() {
    const pending = publishAgentRelease(agentId);
    if (!pending) return;
    setPublishError("");
    try {
      await pending;
      toast.success("Release published. Active sessions retain their configuration.");
    } catch (cause) {
      setPublishError(cause instanceof Error ? cause.message : "Could not publish this agent");
    }
  }

  const current = history.agentId === agentId ? history : { status: "loading" as const };
  const releases = current.status === "ready" ? current.releases : [];
  return <Card className="mb-5">
    <CardHeader><CardTitle>Published releases</CardTitle>
      <CardDescription>Live sessions use the latest published release. Previews capture the current draft when they start. Owners and admins can publish.</CardDescription>
    </CardHeader>
    <CardContent className="space-y-3">
      {publishError && <p role="alert" className="text-sm text-destructive">{publishError}</p>}
      {current.status === "loading" ? (
        <p role="status" className="text-xs">Loading releases…</p>
      ) : current.status === "error" ? (
        <div className="space-y-2">
          <p role="alert" className="text-sm text-destructive">Could not load releases: {current.detail}</p>
          <Button size="sm" variant="secondary" onClick={() => void refresh()}>Retry release history</Button>
        </div>
      ) : <p className="text-xs text-muted-foreground">
        {releases[0] ? `Current release: ${releases[0].id} · ${new Date(releases[0].created_at).toLocaleString()}` : "No published release. Publish before accepting live sessions."}
      </p>}
      <Button disabled={publishing || current.status === "loading"} onClick={() => void publish()}>{publishing ? "Publishing…" : "Publish current draft"}</Button>
      <p className="text-xs text-muted-foreground">Publication freezes prompts, provider selections, tools, procedures, guardrails, workflow and attached knowledge content. Keys remain encrypted connection references and can still be rotated or revoked. Restoring a draft snapshot requires publishing again to change live behavior.</p>
      {releases.length > 1 && <details className="text-xs"><summary>Release history ({releases.length})</summary>
        <ul className="mt-2 space-y-2">{releases.map((release) => <li key={release.id}>{release.label || release.id} · {release.digest.slice(0, 12)} · {new Date(release.created_at).toLocaleString()}</li>)}</ul>
      </details>}
    </CardContent>
  </Card>;
}
