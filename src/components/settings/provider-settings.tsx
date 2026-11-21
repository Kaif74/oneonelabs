"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { listAgents } from "@/lib/oneone-api";
import {
  createProviderConnection, getAgentConnections, listProviderConnections, rotateProviderConnection,
  saveAgentConnections, testProviderConnection, type AgentConnections, type ProviderConnection,
} from "@/lib/provider-client";
import type { Agent } from "@/lib/types";

const selectClass = "h-9 w-full rounded-lg border border-border bg-surface px-3 text-xs";
const emptyBinding: AgentConnections = { llm_connection_id: null, speech_connection_id: null };

export function ProviderSettings() {
  const [connections, setConnections] = React.useState<ProviderConnection[]>([]);
  const [agents, setAgents] = React.useState<Agent[]>([]);
  const [agentId, setAgentId] = React.useState("");
  const [binding, setBinding] = React.useState<AgentConnections>(emptyBinding);
  const [kind, setKind] = React.useState<"llm" | "speech">("llm");
  const [name, setName] = React.useState("");
  const [endpoint, setEndpoint] = React.useState("https://api.openai.com/v1");
  const [model, setModel] = React.useState("");
  const [voice, setVoice] = React.useState("aura-2-asteria-en");
  const [secret, setSecret] = React.useState("");
  const [rotating, setRotating] = React.useState("");
  const [rotationKey, setRotationKey] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [loading, setLoading] = React.useState(true);
  const [bindingLoading, setBindingLoading] = React.useState(false);
  const [error, setError] = React.useState("");

  const reload = React.useCallback(async () => {
    const [records, directory] = await Promise.all([listProviderConnections(), listAgents()]);
    setConnections(records);
    setAgents(directory);
  }, []);
  React.useEffect(() => {
    void reload().catch((e) => setError(e.message)).finally(() => setLoading(false));
  }, [reload]);
  React.useEffect(() => {
    let current = true;
    setBinding(emptyBinding);
    if (!agentId) return;
    setBindingLoading(true);
    void getAgentConnections(agentId).then((next) => { if (current) setBinding(next); })
      .catch((e) => { if (current) setError(e.message); })
      .finally(() => { if (current) setBindingLoading(false); });
    return () => { current = false; };
  }, [agentId]);

  async function perform(action: () => Promise<unknown>, message: string) {
    setBusy(true);
    setError("");
    try {
      await action();
      await reload();
      toast.success(message);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save provider settings");
    } finally { setBusy(false); }
  }

  return <div className="space-y-5">
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <Card>
      <CardHeader><CardTitle>Provider connections</CardTitle>
        <CardDescription>Use your own LLM and Deepgram accounts. One Deepgram key covers both Nova-3 speech-to-text and Deepgram text-to-speech. Workspace owners and admins manage credentials. Provider usage is billed directly to you.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? <p role="status">Loading connections…</p> : connections.length === 0 ? <p className="text-xs text-muted-foreground">Add your first connection below.</p> : connections.map((record) => <div key={record.id} className="space-y-2 rounded-lg border border-border p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div><p className="text-sm font-medium">{record.name}</p><p className="text-xs text-muted-foreground">{record.kind} · {record.model} · {record.status}</p></div>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void perform(async () => {
                const result = await testProviderConnection(record.id);
                if (result.status !== "connected") throw new Error("Connection test failed. Check credentials, endpoint and account permissions.");
              }, "Connection authenticated. Voice and tool quality still require testing.")}>Test</Button>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => { setRotating(record.id); setRotationKey(""); }}>Rotate key</Button>
            </div>
          </div>
          {rotating === record.id && <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void perform(async () => { const key = rotationKey; setRotationKey(""); await rotateProviderConnection(record.id, key); setRotating(""); }, "Key rotated. Test the connection again."); }}>
            <Input aria-label={`New API key for ${record.name}`} type="password" autoComplete="new-password" required value={rotationKey} onChange={(e) => setRotationKey(e.target.value)} />
            <Button type="submit" disabled={busy || !rotationKey}>Save key</Button>
            <Button type="button" variant="outline" onClick={() => { setRotating(""); setRotationKey(""); }}>Cancel</Button>
          </form>}
        </div>)}
        <form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); void perform(async () => {
          const api_key = secret; setSecret("");
          await createProviderConnection({ name, kind, endpoint, model, voice, api_key }); setName("");
        }, "Connection saved. Test it and assign it to an agent."); }}>
          <label className="space-y-1 text-xs">Connection name<Input required value={name} maxLength={120} onChange={(e) => setName(e.target.value)} /></label>
          <label className="space-y-1 text-xs">Provider type<select className={selectClass} value={kind} onChange={(e) => { const next = e.target.value as typeof kind; setKind(next); setEndpoint(next === "speech" ? "https://api.deepgram.com" : "https://api.openai.com/v1"); setModel(next === "speech" ? "nova-3" : ""); }}><option value="llm">Compatible streaming LLM</option><option value="speech">Deepgram speech (STT + TTS)</option></select></label>
          <label className="space-y-1 text-xs">HTTPS endpoint<Input type="url" required value={endpoint} disabled={kind === "speech"} onChange={(e) => setEndpoint(e.target.value)} /></label>
          <label className="space-y-1 text-xs">{kind === "speech" ? "STT model" : "Model"}<Input required value={model} disabled={kind === "speech"} maxLength={100} onChange={(e) => setModel(e.target.value)} /></label>
          {kind === "speech" && <label className="space-y-1 text-xs">TTS voice (Deepgram)<Input required value={voice} pattern="aura-[a-z0-9-]+|flux-[a-z]+-(en|hi)" onChange={(e) => setVoice(e.target.value)} /></label>}
          <label className="space-y-1 text-xs">API key<Input type="password" autoComplete="new-password" required value={secret} maxLength={4096} onChange={(e) => setSecret(e.target.value)} /></label>
          <div className="sm:col-span-2"><Button type="submit" disabled={busy || loading}>Save connection</Button></div>
        </form>
        <p className="text-xs text-muted-foreground">Custom LLM hosts require the deployment administrator to enable the hostname. One Deepgram key is used for both directions: Nova-3 multilingual transcription (STT) and the selected Deepgram voice (TTS). Connection tests verify account authentication; they do not certify streaming, model availability or voice quality.</p>
      </CardContent>
    </Card>
    <Card><CardHeader><CardTitle>Agent providers</CardTitle><CardDescription>Assign connections, then open the agent preview for a conversation.</CardDescription></CardHeader>
      <CardContent><form className="grid gap-3" onSubmit={(e) => { e.preventDefault(); void perform(() => saveAgentConnections(agentId, binding), "Agent connections saved"); }}>
        <label className="text-xs">Agent<select className={selectClass} value={agentId} onChange={(e) => setAgentId(e.target.value)}><option value="">Choose agent</option>{agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}</select></label>
        {(["llm", "speech"] as const).map((providerKind) => <label className="text-xs" key={providerKind}>{providerKind === "llm" ? "LLM connection" : "Speech connection"}<select className={selectClass} disabled={!agentId || bindingLoading || busy} value={binding[`${providerKind}_connection_id`] ?? ""} onChange={(e) => setBinding((prev) => ({ ...prev, [`${providerKind}_connection_id`]: e.target.value || null }))}><option value="">Unassigned</option>{connections.filter((record) => record.kind === providerKind).map((record) => <option key={record.id} value={record.id}>{record.name} ({record.status})</option>)}</select></label>)}
        <div><Button type="submit" disabled={!agentId || busy || bindingLoading}>Save agent providers</Button></div>
      </form></CardContent>
    </Card>
  </div>;
}
