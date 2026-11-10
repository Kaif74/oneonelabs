"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { request } from "@/lib/oneone-api";

interface PublishedRelease {
  id: string;
  agent_id: string;
  label: string;
  digest: string;
  created_at: string;
}

export function PublicationPanel({ agentId }: { agentId: string }) {
  const [releases, setReleases] = React.useState<PublishedRelease[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const path = `/agents/${encodeURIComponent(agentId)}`;
  const refresh = React.useCallback(async () => {
    setReleases(await request<PublishedRelease[]>(`${path}/releases`));
  }, [path]);
  React.useEffect(() => {
    void refresh().catch((cause) => setError(cause.message)).finally(() => setLoading(false));
  }, [refresh]);

  async function publish() {
    setBusy(true);
    setError("");
    try {
      await request<PublishedRelease>(`${path}/publish`, { method: "POST", body: {} });
      await refresh();
      toast.success("Release published. Active sessions retain their configuration.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not publish this agent");
    } finally { setBusy(false); }
  }

  return <Card className="mb-5">
    <CardHeader><CardTitle>Published releases</CardTitle>
      <CardDescription>Live sessions use the latest published release. Previews capture the current draft when they start. Owners and admins can publish.</CardDescription>
    </CardHeader>
    <CardContent className="space-y-3">
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      {loading ? <p role="status" className="text-xs">Loading releases…</p> : <p className="text-xs text-muted-foreground">
        {releases[0] ? `Current release: ${releases[0].id} · ${new Date(releases[0].created_at).toLocaleString()}` : "No published release. Publish before accepting live sessions."}
      </p>}
      <Button disabled={busy || loading} onClick={() => void publish()}>{busy ? "Publishing…" : "Publish current draft"}</Button>
      <p className="text-xs text-muted-foreground">Publication freezes prompts, provider selections, tools, procedures, guardrails, workflow and attached knowledge content. Keys remain encrypted connection references and can still be rotated or revoked. Restoring a draft snapshot requires publishing again to change live behavior.</p>
      {releases.length > 1 && <details className="text-xs"><summary>Release history ({releases.length})</summary>
        <ul className="mt-2 space-y-2">{releases.map((release) => <li key={release.id}>{release.label || release.id} · {release.digest.slice(0, 12)} · {new Date(release.created_at).toLocaleString()}</li>)}</ul>
      </details>}
    </CardContent>
  </Card>;
}
