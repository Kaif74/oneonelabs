"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  createProviderConnection, DEEPGRAM_ENDPOINT, getAgentConnections, GROQ_ENDPOINT,
  listConnectionModels, listProviderConnections, previewProviderModels, rotateProviderConnection,
  saveAgentConnections, saveConnectionModels, testProviderConnection,
  type AgentConnections, type ModelOption, type ProviderConnection, type ProviderModelCatalog,
} from "@/lib/provider-client";
import type { AgentDirectoryEntry } from "@/lib/types";

const selectClass = "h-9 w-full rounded-lg border border-border bg-surface px-3 text-xs";
const emptyBinding: AgentConnections = { llm_connection_id: null, speech_connection_id: null };

function ModelSelect({ label, value, options, onChange, disabled, allowCustom = false }: {
  label: string;
  value: string;
  options: ModelOption[];
  onChange: (value: string) => void;
  disabled: boolean;
  allowCustom?: boolean;
}) {
  const modelListId = React.useId();
  if (allowCustom) {
    return (
      <label className="space-y-1 text-xs">
        {label}
        <Input value={value} list={modelListId} onChange={(event) => onChange(event.target.value)}
          disabled={disabled} required maxLength={100} pattern="(?:aura|flux)-[a-z0-9]+(?:-[a-z0-9]+)+" />
        <datalist id={modelListId}>
          {options.map((option) => <option key={option.id} value={option.id}>{option.name}</option>)}
        </datalist>
      </label>
    );
  }
  return (
    <label className="space-y-1 text-xs">
      {label}
      <select
        className={selectClass}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
        required
      >
        <option value="">Choose a model</option>
        {value && !options.some((option) => option.id === value) && (
          <option value={value}>{value} (current)</option>
        )}
        {options.map((option) => (
          <option key={option.id} value={option.id}>
            {option.name === option.id ? option.id : `${option.name} · ${option.id}`}
          </option>
        ))}
      </select>
    </label>
  );
}

type ProviderType = "custom" | "deepgram" | "groq";
type ModelEdit = { id: string; model: string; voice: string; catalog: ProviderModelCatalog };

export type ProviderSettingsData = { connections: ProviderConnection[]; agents: AgentDirectoryEntry[] };

export function ProviderSettings({ data, reload, busy, runAction, updateConnection }: {
  data: ProviderSettingsData | null;
  reload: () => Promise<void>;
  busy: boolean;
  runAction: (action: () => Promise<void>) => Promise<void>;
  updateConnection: (connection: ProviderConnection) => void;
}) {
  const connections = data?.connections ?? [];
  const agents = data?.agents ?? [];
  const [agentId, setAgentId] = React.useState("");
  const [binding, setBinding] = React.useState<AgentConnections>(emptyBinding);
  const [provider, setProvider] = React.useState<ProviderType>("custom");
  const kind = provider === "deepgram" ? "speech" : "llm";
  const [catalog, setCatalog] = React.useState<ProviderModelCatalog | null>(null);
  const [editing, setEditing] = React.useState<ModelEdit | null>(null);
  const [catalogBusy, setCatalogBusy] = React.useState(false);
  const [name, setName] = React.useState("");
  const [endpoint, setEndpoint] = React.useState("https://api.openai.com/v1");
  const [model, setModel] = React.useState("");
  const [voice, setVoice] = React.useState("");
  const [secret, setSecret] = React.useState("");
  const [rotating, setRotating] = React.useState("");
  const [rotationKey, setRotationKey] = React.useState("");
  const [loadFailed, setLoadFailed] = React.useState(false);
  const loading = !data && !loadFailed;
  const [bindingLoading, setBindingLoading] = React.useState(false);
  const [error, setError] = React.useState("");

  React.useEffect(() => {
    if (data || loadFailed) return;
    let active = true;
    void reload().catch((e) => {
      if (!active) return;
      setError(e instanceof Error ? e.message : "Could not load connections");
      setLoadFailed(true);
    });
    return () => { active = false; };
  }, [data, loadFailed, reload]);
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

  function perform(action: () => Promise<unknown>, message: string) {
    return runAction(async () => {
      setError("");
      try {
        await action();
        toast.success(message);
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Could not save provider settings");
      }
    });
  }

  function testConnection(id: string) {
    return perform(async () => {
      const result = await testProviderConnection(id);
      updateConnection(result);
      if (result.status !== "connected") {
        throw new Error("Connection test failed. Check credentials, endpoint and account permissions.");
      }
    }, "Connection authenticated. Voice and tool quality still require testing.");
  }

  async function loadCatalog(record?: ProviderConnection) {
    setCatalogBusy(true);
    setError("");
    try {
      if (record) {
        const available = await listConnectionModels(record.id);
        setEditing({ id: record.id, model: record.model, voice: record.voice, catalog: available });
      } else if (provider !== "custom") {
        const available = await previewProviderModels(provider, secret);
        if (provider === "deepgram" ? !available.stt.length || !available.tts.length : !available.llm.length) {
          throw new Error("The provider returned no compatible models for this connection.");
        }
        setCatalog(available);
        setModel(available.stt.some(({ id }) => id === "nova-3") ? "nova-3" : "");
        setVoice(available.tts.some(({ id }) => id === "aura-2-asteria-en") ? "aura-2-asteria-en" : "");
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load models");
    } finally {
      setCatalogBusy(false);
    }
  }

  function selectProvider(next: ProviderType) {
    setProvider(next);
    setEndpoint(
      next === "deepgram" ? DEEPGRAM_ENDPOINT : next === "groq" ? GROQ_ENDPOINT : "https://api.openai.com/v1"
    );
    setSecret("");
    setCatalog(null);
    setModel("");
    setVoice("");
  }

  return <div className="space-y-5">
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <Card>
      <CardHeader><CardTitle>Provider connections</CardTitle>
        <CardDescription>Use your own LLM and Deepgram accounts. One Deepgram key covers speech recognition and synthesis. Workspace owners and admins manage credentials. Provider usage is billed directly to you.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? <p role="status">Loading connections…</p> : !data ? (
          <Button size="sm" variant="outline" onClick={() => { setError(""); setLoadFailed(false); }}>Retry loading connections</Button>
        ) : connections.length === 0 ? <p className="text-xs text-muted-foreground">Add your first connection below.</p> : connections.map((record) => <div key={record.id} className="space-y-2 rounded-lg border border-border p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div><p className="text-sm font-medium">{record.name}</p><p className="text-xs text-muted-foreground">{record.model}{record.kind === "speech" && ` · ${record.voice}`} · {record.status}</p></div>
            <div className="flex gap-2">
              {([GROQ_ENDPOINT, DEEPGRAM_ENDPOINT].includes(record.endpoint)) && (
                <Button size="sm" variant="outline" disabled={busy || catalogBusy || !record.has_credentials}
                  onClick={() => void loadCatalog(record)}>Change models</Button>
              )}
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void testConnection(record.id)}>Test</Button>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => { setRotating(record.id); setRotationKey(""); }}>Rotate key</Button>
            </div>
          </div>
          {editing?.id === record.id && (
            <form className="grid gap-3 sm:grid-cols-2" onSubmit={(event) => {
              event.preventDefault();
              void perform(async () => {
                const result = await saveConnectionModels(record.id, editing.model, record.kind === "speech" ? editing.voice : undefined);
                updateConnection(result);
                setEditing(null);
              }, "Models saved for new preview sessions.");
            }}>
              <ModelSelect
                label={record.kind === "speech" ? "STT model" : "Groq model"}
                options={record.kind === "speech" ? editing.catalog.stt : editing.catalog.llm}
                value={editing.model}
                onChange={(model) => setEditing({ ...editing, model })}
                disabled={busy}
              />
              {record.kind === "speech" && (
                <ModelSelect label="TTS model / voice" options={editing.catalog.tts} allowCustom
                  value={editing.voice} onChange={(voice) => setEditing({ ...editing, voice })} disabled={busy} />
              )}
              <div className="flex gap-2 sm:col-span-2">
                <Button type="submit" disabled={busy}>Save models</Button>
                <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing(null)}>Cancel</Button>
              </div>
            </form>
          )}
          {rotating === record.id && <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); void perform(async () => {
            const key = rotationKey;
            setRotationKey("");
            updateConnection(await rotateProviderConnection(record.id, key));
            setRotating("");
          }, "Key rotated. Test the connection again."); }}>
            <Input aria-label={`New API key for ${record.name}`} type="password" autoComplete="new-password" required value={rotationKey} onChange={(e) => setRotationKey(e.target.value)} />
            <Button type="submit" disabled={busy || !rotationKey}>Save key</Button>
            <Button type="button" variant="outline" onClick={() => { setRotating(""); setRotationKey(""); }}>Cancel</Button>
          </form>}
        </div>)}
        <form className="grid gap-3 sm:grid-cols-2" onSubmit={(e) => {
          e.preventDefault();
          if (!data) return;
          void perform(async () => {
            const api_key = secret;
            setSecret("");
            updateConnection(await createProviderConnection({ name, kind, endpoint, model, voice: voice || "aura-2-asteria-en", api_key }));
            setName(""); setCatalog(null); setModel(""); setVoice("");
          }, "Connection saved. Test it and assign it to an agent.");
        }}>
          <label className="space-y-1 text-xs">Connection name<Input required value={name} maxLength={120} onChange={(e) => setName(e.target.value)} /></label>
          <label className="space-y-1 text-xs">Provider type
            <select className={selectClass} value={provider} disabled={catalogBusy}
              onChange={(event) => selectProvider(event.target.value as ProviderType)}>
              <option value="custom">Compatible streaming LLM</option>
              <option value="groq">Groq</option>
              <option value="deepgram">Deepgram speech (STT + TTS)</option>
            </select>
          </label>
          {provider === "custom" && <>
            <label className="space-y-1 text-xs">HTTPS endpoint
              <Input type="url" required value={endpoint} onChange={(e) => setEndpoint(e.target.value)} />
            </label>
            <label className="space-y-1 text-xs">Model
              <Input required value={model} maxLength={100} onChange={(e) => setModel(e.target.value)} />
            </label>
          </>}
          <label className="space-y-1 text-xs">API key
            <Input type="password" autoComplete="new-password" required value={secret}
              disabled={catalogBusy} maxLength={4096} onChange={(e) => {
                setSecret(e.target.value);
                setCatalog(null);
                if (provider !== "custom") { setModel(""); setVoice(""); }
              }} />
          </label>
          {provider !== "custom" && <>
            <div className="flex items-end">
              <Button type="button" variant="outline" disabled={!secret.trim() || busy || catalogBusy}
                onClick={() => void loadCatalog()}>
                {catalogBusy ? "Loading models…" : "Load models"}
              </Button>
            </div>
            <ModelSelect label={kind === "speech" ? "STT model" : "Groq model"} value={model}
              onChange={setModel} options={(kind === "speech" ? catalog?.stt : catalog?.llm) ?? []}
              disabled={!catalog || catalogBusy} />
            {kind === "speech" && <ModelSelect label="TTS model / voice" value={voice} allowCustom
              onChange={setVoice} options={catalog?.tts ?? []} disabled={!catalog || catalogBusy} />}
          </>}
          <div className="sm:col-span-2">
            <Button type="submit" disabled={busy || !data || catalogBusy || !model || (kind === "speech" && !voice)}>
              Save connection
            </Button>
          </div>
        </form>
        <p className="text-xs text-muted-foreground">An agent’s voice override takes precedence over the speech connection’s default. Model changes apply to new previews. Publish a new release to apply them to live agents.</p>
      </CardContent>
    </Card>
    <Card><CardHeader><CardTitle>Agent providers</CardTitle><CardDescription>Assign connections, then open the agent preview for a conversation.</CardDescription></CardHeader>
      <CardContent><form className="grid gap-3" onSubmit={(e) => { e.preventDefault(); void perform(() => saveAgentConnections(agentId, binding), "Agent connections saved"); }}>
        <label className="text-xs">Agent<select className={selectClass} disabled={busy} value={agentId} onChange={(e) => setAgentId(e.target.value)}><option value="">Choose agent</option>{agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}</select></label>
        {(["llm", "speech"] as const).map((providerKind) => <label className="text-xs" key={providerKind}>{providerKind === "llm" ? "LLM connection" : "Speech connection"}<select className={selectClass} disabled={!agentId || bindingLoading || busy} value={binding[`${providerKind}_connection_id`] ?? ""} onChange={(e) => setBinding((prev) => ({ ...prev, [`${providerKind}_connection_id`]: e.target.value || null }))}><option value="">Unassigned</option>{connections.filter((record) => record.kind === providerKind).map((record) => <option key={record.id} value={record.id}>{record.name} ({record.status})</option>)}</select></label>)}
        <div><Button type="submit" disabled={!agentId || busy || bindingLoading}>Save agent providers</Button></div>
      </form></CardContent>
    </Card>
  </div>;
}
