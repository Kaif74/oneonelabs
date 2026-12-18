"use client";

import * as React from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  createProviderConnection, DEEPGRAM_ENDPOINT, ELEVENLABS_DEFAULT_VOICE, getAgentConnections,
  getProviderCatalog, GROQ_ENDPOINT,
  isVerifiablePreset,
  listConnectionModels, previewProviderModels, rotateProviderConnection,
  saveAgentConnections, saveConnectionModels, testProviderConnection, verificationErrorMessage,
  verifyAndConnectProvider,
  type AgentConnections, type ModelOption, type ProviderCatalog, type ProviderCatalogEntry,
  type ProviderConnection, type ProviderModelCatalog,
} from "@/lib/provider-client";
import { ApiError } from "@/lib/oneone-api";
import type { AgentDirectoryEntry } from "@/lib/types";

const selectClass = "h-9 w-full rounded-lg border border-border bg-surface px-3 text-xs";
const emptyBinding: AgentConnections = {
  llm_connection_id: null, speech_connection_id: null, tts_connection_id: null,
};

function connectionStatus(record: ProviderConnection): string {
  if (record.status === "revoked") return "Revoked";
  if (!record.has_credentials) return "No key saved";
  if (record.status === "error") return "Configured · Access check failed";
  if (record.status === "connected") return "Configured · Access checked";
  return "Configured";
}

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

type ModelEdit = { id: string; model: string; voice: string; catalog: ProviderModelCatalog };

// Only Groq and Deepgram expose a live model catalog; their model picker loads
// options on demand instead of offering a free-text datalist. Identify them by
// provider id or by their endpoint so generic/self-hosted entries stay editable.
function modelCatalogProviderFor(entry: ProviderCatalogEntry | undefined): "groq" | "deepgram" | null {
  if (!entry) return null;
  if (entry.id === "groq" || entry.endpoint === GROQ_ENDPOINT) return "groq";
  if (entry.id === "deepgram" || entry.endpoint === DEEPGRAM_ENDPOINT) return "deepgram";
  return null;
}

export type ProviderSettingsData = { connections: ProviderConnection[]; agents: AgentDirectoryEntry[] };

export function ProviderSettings({ data, providerSetupAllowed, reload, busy, runAction, updateConnection }: {
  data: ProviderSettingsData | null;
  providerSetupAllowed: boolean;
  reload: () => Promise<void>;
  busy: boolean;
  runAction: (action: () => Promise<void>) => Promise<void>;
  updateConnection: (connection: ProviderConnection) => void;
}) {
  const connections = data?.connections ?? [];
  const agents = data?.agents ?? [];
  const [agentId, setAgentId] = React.useState("");
  const [binding, setBinding] = React.useState<AgentConnections>(emptyBinding);
  const [provider, setProvider] = React.useState("custom");
  const [kind, setKind] = React.useState<"llm" | "speech">("llm");
  const [providerCatalog, setProviderCatalog] = React.useState<ProviderCatalog | null>(null);
  const [catalogLoadFailed, setCatalogLoadFailed] = React.useState(false);
  const [catalogAttempt, setCatalogAttempt] = React.useState(0);
  const [catalog, setCatalog] = React.useState<ProviderModelCatalog | null>(null);
  const [editing, setEditing] = React.useState<ModelEdit | null>(null);
  const [catalogBusy, setCatalogBusy] = React.useState(false);
  const catalogPending = React.useRef(false);
  const [name, setName] = React.useState("");
  const [endpoint, setEndpoint] = React.useState("https://api.openai.com/v1");
  const [model, setModel] = React.useState("");
  const [voice, setVoice] = React.useState("");
  const keyInput = React.useRef<HTMLInputElement>(null);
  const [keyReady, setKeyReady] = React.useState(false);
  const [rotating, setRotating] = React.useState("");
  const rotationInput = React.useRef<HTMLInputElement>(null);
  const [rotationReady, setRotationReady] = React.useState(false);
  const [loadFailed, setLoadFailed] = React.useState(false);
  const loading = !data && !loadFailed;
  const [bindingLoading, setBindingLoading] = React.useState(false);
  const [error, setError] = React.useState("");
  const [connectionError, setConnectionError] = React.useState("");
  const focusKeyAfterFailure = React.useRef(false);
  const [verifying, setVerifying] = React.useState(false);
  const [verified, setVerified] = React.useState<{ label: string; model: string; voice?: string } | null>(null);
  const hasAvailableProviders = providerCatalog &&
    (providerCatalog.allow_custom || providerCatalog.providers.length > 0);
  const canAddConnection = providerSetupAllowed && hasAvailableProviders;
  const selectedEntry = providerCatalog?.providers.find((entry) => entry.id === provider);
  const verifiable = isVerifiablePreset(selectedEntry) ? selectedEntry : undefined;
  const isElevenLabs = verifiable?.id === "elevenlabs";
  const previewTts = connections.filter((record) => record.kind === "tts" &&
    record.has_credentials && record.status === "connected");
  const modelCatalogProvider = verifiable ? null : modelCatalogProviderFor(selectedEntry);
  // Custom providers and generic allowlisted hosts need an editable endpoint;
  // registry entries keep the hidden prefilled endpoint.
  const showEndpoint = provider === "custom" || selectedEntry?.known === false;
  const modelListId = React.useId();
  const providerSelectId = React.useId();
  const keyHintId = React.useId();
  const connectionErrorId = React.useId();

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
  React.useEffect(() => {
    if (!providerSetupAllowed) return;
    let current = true;
    void getProviderCatalog()
      .then((next) => {
        if (!current) return;
        const preset = next.providers.find(isVerifiablePreset);
        const first = preset ?? (!next.allow_custom ? next.providers[0] : undefined);
        if (first) {
          setProvider(first.id);
          setKind(first.kind === "speech" ? "speech" : "llm");
          setEndpoint(first.endpoint);
          setModel(preset?.default_model ?? "");
        }
        setProviderCatalog(next);
      })
      .catch(() => { if (current) setCatalogLoadFailed(true); });
    return () => { current = false; };
  }, [catalogAttempt, providerSetupAllowed]);

  React.useEffect(() => {
    if (!busy && connectionError && focusKeyAfterFailure.current) {
      focusKeyAfterFailure.current = false;
      keyInput.current?.focus();
    }
  }, [busy, connectionError]);

  function perform(
    action: () => Promise<unknown>,
    message: string,
    describeError?: (error: unknown) => string,
    reportError = setError,
  ) {
    return runAction(async () => {
      setError("");
      setVerified(null);
      try {
        await action();
        toast.success(message);
      } catch (cause) {
        reportError(describeError?.(cause) ?? (cause instanceof Error ? cause.message : "Could not save provider settings"));
      }
    });
  }

  // Keep the raw value in the password input, not React state or a rendered
  // value attribute. Clear it on submission or provider changes.
  function clearKey() {
    if (keyInput.current) keyInput.current.value = "";
    setKeyReady(false);
  }

  function clearRotationKey() {
    if (rotationInput.current) rotationInput.current.value = "";
    setRotationReady(false);
  }

  function testConnection(id: string) {
    return perform(async () => {
      const result = await testProviderConnection(id);
      updateConnection(result);
      if (result.status !== "connected") {
        throw new Error("Connection test failed. Check credentials, endpoint and account permissions.");
      }
    }, "Provider access checked. Model responses, voice, and tools were not tested.", (cause) =>
      cause instanceof ApiError && cause.status === 409
        ? "The saved key changed or was revoked during the check. Refresh the connections and try again."
        : "The access check failed. Check the saved key, endpoint, and provider permissions.");
  }

  async function loadCatalog(record?: ProviderConnection) {
    if (catalogPending.current || busy) return;
    catalogPending.current = true;
    setCatalogBusy(true);
    setError("");
    try {
      if (record) {
        const available = await listConnectionModels(record.id);
        setEditing({ id: record.id, model: record.model, voice: record.voice, catalog: available });
      } else if (modelCatalogProvider) {
        const key = keyInput.current?.value;
        if (!key?.trim()) return;
        const available = await previewProviderModels(modelCatalogProvider, key);
        if (modelCatalogProvider === "deepgram" ? !available.stt.length || !available.tts.length : !available.llm.length) {
          throw new Error("The provider returned no compatible models for this connection.");
        }
        setCatalog(available);
        setModel(available.stt.some(({ id }) => id === "nova-3") ? "nova-3" : "");
        setVoice(available.tts.some(({ id }) => id === "aura-2-asteria-en") ? "aura-2-asteria-en" : "");
      }
    } catch {
      setError("Could not load compatible models. Check the provider key and account permissions, then retry.");
    } finally {
      catalogPending.current = false;
      setCatalogBusy(false);
    }
  }

  function selectProvider(next: string) {
    if (catalogPending.current || busy) return;
    const entry = providerCatalog?.providers.find((item) => item.id === next);
    setProvider(next);
    setKind(entry?.kind === "speech" ? "speech" : "llm");
    setEndpoint(entry ? entry.endpoint : "https://api.openai.com/v1");
    clearKey();
    setCatalog(null);
    setModel(isVerifiablePreset(entry) ? entry.default_model : "");
    setVoice("");
    setName("");
    setError("");
    setConnectionError("");
    setVerified(null);
  }

  function submitConnection(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data || !canAddConnection || busy || catalogPending.current) return;
    const apiKey = keyInput.current?.value;
    if (!apiKey?.trim() ||
        (!verifiable && (!name.trim() || !model.trim() || (kind === "speech" && !voice)))) return;
    void perform(async () => {
      setConnectionError("");
      clearKey();
      if (verifiable) {
        setVerifying(true);
        try {
          const result = await verifyAndConnectProvider(verifiable, apiKey.trim(), {
            name: name.trim() || undefined,
            model: model.trim() || undefined,
            voice: isElevenLabs ? voice.trim() || undefined : undefined,
          });
          updateConnection(result.connection);
          setVerified({
            label: verifiable.label,
            model: result.verification.model,
            voice: result.verification.capability === "tts" ? result.verification.voice : undefined,
          });
        } finally {
          setVerifying(false);
        }
      } else {
        const connection = await createProviderConnection({
          name: name.trim(), kind, endpoint, model: model.trim(), voice: voice || "aura-2-asteria-en", api_key: apiKey,
        });
        updateConnection(connection);
      }
      setName(""); setCatalog(null); setModel(verifiable?.default_model ?? ""); setVoice("");
    },
    isElevenLabs ? "Checked voice access and saved the ElevenLabs connection."
      : verifiable ? "Verified a non-streaming text response and saved the connection."
        : "Connection configured. Check access before assigning it to an agent.",
    verifiable ? verificationErrorMessage : () =>
      "Could not save the connection. Check the endpoint, model, and key, then try again.",
    (message) => {
      focusKeyAfterFailure.current = true;
      setConnectionError(message);
    });
  }

  return <div className="space-y-5">
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <Card>
      <CardHeader><CardTitle>Provider connections</CardTitle>
        <CardDescription>Use your own provider accounts. Deepgram handles recognition and default synthesis. ElevenLabs is optional for Browser Voice Preview only. Workspace owners and admins manage credentials. Provider usage is billed directly to you.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {loading ? <p role="status">Loading connections…</p> : !data ? (
          <Button size="sm" variant="outline" onClick={() => { setError(""); setLoadFailed(false); }}>Retry loading connections</Button>
        ) : connections.length === 0 ? <p className="text-xs text-muted-foreground">Add your first connection below.</p> : connections.map((record) => <div key={record.id} className="space-y-2 rounded-lg border border-border p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div><p className="text-sm font-medium">{record.name}</p><p className="text-xs text-muted-foreground">{record.model}{record.kind !== "llm" && ` · ${record.voice}`} · {connectionStatus(record)}</p></div>
            <div className="flex gap-2">
              {([GROQ_ENDPOINT, DEEPGRAM_ENDPOINT].includes(record.endpoint)) && (
                <Button size="sm" variant="outline" disabled={busy || catalogBusy || !record.has_credentials}
                  onClick={() => void loadCatalog(record)}>Change models</Button>
              )}
              <Button size="sm" variant="outline" disabled={busy || catalogBusy || !record.has_credentials} onClick={() => void testConnection(record.id)}>Check access</Button>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => { clearRotationKey(); setRotating(record.id); }}>Rotate key</Button>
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
          {rotating === record.id && <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault();
            const key = rotationInput.current?.value;
            if (busy || !key?.trim()) return;
            void perform(async () => {
            clearRotationKey();
            updateConnection(await rotateProviderConnection(record.id, key));
            setRotating("");
          }, "Key rotated. Check access again.", () => "Could not rotate the key. Check your permissions, then try again."); }}>
            <Input aria-label={`New API key for ${record.name}`} type="password" autoComplete="new-password" required
              ref={rotationInput} maxLength={4096} disabled={busy} onChange={(e) => setRotationReady(!!e.target.value.trim())} />
            <Button type="submit" disabled={busy || !rotationReady}>Save key</Button>
            <Button type="button" variant="outline" disabled={busy} onClick={() => { clearRotationKey(); setRotating(""); }}>Cancel</Button>
          </form>}
        </div>)}
        {providerSetupAllowed && (catalogLoadFailed ? (
          <div className="space-y-2">
            <p role="alert" className="text-sm text-destructive">Could not load enabled providers. Your saved connections are unchanged.</p>
            <Button size="sm" variant="outline" onClick={() => {
              setCatalogLoadFailed(false);
              setCatalogAttempt((attempt) => attempt + 1);
            }}>Retry loading providers</Button>
          </div>
        ) : !providerCatalog && <p role="status" className="text-xs text-muted-foreground">Loading providers…</p>)}
        {!providerSetupAllowed && (
          <p className="text-xs text-muted-foreground">Only signed-in workspace owners and admins can add provider connections.</p>
        )}
        {providerSetupAllowed && providerCatalog && !hasAvailableProviders && (
          <p className="text-xs text-muted-foreground">No providers are enabled for this deployment.</p>
        )}
        {canAddConnection && <form onSubmit={submitConnection}>
          <fieldset className="grid min-w-0 gap-3 sm:grid-cols-2" disabled={busy || catalogBusy} aria-busy={verifying}>
            <legend className="mb-2 text-sm font-medium">Add a connection</legend>
            <div className="space-y-1 text-xs">
              <label htmlFor={providerSelectId} className="block">Provider type</label>
              <select id={providerSelectId} className={selectClass} value={provider} onChange={(event) => selectProvider(event.target.value)}>
                {providerCatalog?.providers.map((entry) => (
                  <option key={entry.id} value={entry.id}>{entry.label} ({entry.kind === "llm" ? "text model" : entry.kind === "tts" ? "preview synthesis" : "speech"})</option>
                ))}
                {providerCatalog?.allow_custom && <option value="custom">Custom provider (advanced)</option>}
              </select>
            </div>
            <label className="space-y-1 text-xs">API key
              <Input ref={keyInput} type="password" autoComplete="new-password" spellCheck={false} required
                aria-describedby={connectionError ? `${keyHintId} ${connectionErrorId}` : keyHintId} maxLength={4096} onChange={(e) => {
                  setKeyReady(!!e.target.value.trim());
                  setCatalog(null);
                  if (modelCatalogProvider) { setModel(""); setVoice(""); }
                }} />
            </label>
            {verifiable ? (
              <>
                <p id={keyHintId} className="break-words text-xs text-muted-foreground sm:col-span-2">
                  {isElevenLabs
                    ? "Checks access to the selected ElevenLabs voice before saving. No speech is generated by this check. Use a key with voice read and text-to-speech permissions."
                    : <>Check <code>{model || verifiable.default_model}</code> at {verifiable.endpoint} with one small, non-streaming text request before saving. This does not test live agents, streaming, voice, or tools. Provider usage may be billed.</>}
                </p>
                <details key={verifiable.id} className="rounded-lg border border-border p-2 sm:col-span-2">
                  <summary className="cursor-pointer rounded px-1 text-xs font-medium focus-visible:outline focus-visible:outline-2">Advanced options</summary>
                  <div className="mt-2 grid gap-3 sm:grid-cols-2">
                    <label className="space-y-1 text-xs">Connection name (optional)
                      <Input value={name} placeholder={verifiable.label} maxLength={120} onChange={(e) => setName(e.target.value)} />
                    </label>
                    <div className="space-y-1 text-xs">
                      <label htmlFor={modelListId} className="block">{isElevenLabs ? "Synthesis model" : "Text model"}</label>
                      <select id={modelListId} className={selectClass} value={model} onChange={(e) => setModel(e.target.value)}>
                        {[...new Set(verifiable.models)].map((option) => <option key={option} value={option}>{option}</option>)}
                      </select>
                    </div>
                    {isElevenLabs && <label className="space-y-1 text-xs">Voice ID (optional)
                      <Input value={voice} placeholder={ELEVENLABS_DEFAULT_VOICE} maxLength={20}
                        pattern="[A-Za-z0-9]{20}" onChange={(event) => setVoice(event.target.value)} />
                    </label>}
                  </div>
                </details>
              </>
            ) : (
              <>
                <p id={keyHintId} className="text-xs text-muted-foreground sm:col-span-2">
                  {provider === "custom" || selectedEntry?.known === false
                    ? "Use a compatible HTTPS base URL. The supported text protocol is OpenAI-compatible Chat Completions."
                    : "Saving configures the connection. Check access separately before assigning it to an agent."}
                </p>
                <label className="space-y-1 text-xs">Connection name
                  <Input required value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
                </label>
                {showEndpoint && (
                  <label className="space-y-1 text-xs">HTTPS endpoint
                    <Input type="url" required pattern="https://.+" value={endpoint} onChange={(e) => setEndpoint(e.target.value)} />
                  </label>
                )}
                {!modelCatalogProvider && (
                  <label className="space-y-1 text-xs">Model
                    <Input required value={model} list={selectedEntry?.models.length ? modelListId : undefined}
                      maxLength={100} onChange={(e) => setModel(e.target.value)} />
                    {!!selectedEntry?.models.length && <datalist id={modelListId}>
                      {selectedEntry.models.map((option) => <option key={option} value={option} />)}
                    </datalist>}
                  </label>
                )}
                {modelCatalogProvider && <>
                  <div className="flex items-end">
                    <Button type="button" variant="outline" disabled={!keyReady || catalogBusy}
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
              </>
            )}
            <div className="sm:col-span-2">
              <Button type="submit" disabled={!data || !keyReady || (!verifiable && (!name.trim() || !model.trim() || (kind === "speech" && !voice)))}>
                {verifying ? "Verifying…" : verifiable ? "Verify & connect" : "Save connection"}
              </Button>
            </div>
          </fieldset>
          {connectionError && <p id={connectionErrorId} role="alert" className="mt-2 text-sm text-destructive">{connectionError}</p>}
          <div role="status" className="mt-2 text-xs text-muted-foreground">
            {verifying ? (isElevenLabs ? "Checking voice access…" : "Checking the provider’s text response…") : verified &&
              (verified.voice
                ? <>Checked access to {verified.label} voice {verified.voice}. Synthesis was not tested. Connection saved, not assigned to an agent.</>
                : <>Verified one non-streaming {verified.label} text response with {verified.model}. Connection saved, not assigned to an agent.</>)}
          </div>
        </form>}
        <p className="text-xs text-muted-foreground">When using Deepgram synthesis, the agent’s voice override takes precedence over the speech connection’s default. Model changes apply to new previews. Publish a new release to apply Deepgram changes to live agents.</p>
      </CardContent>
    </Card>
    <Card><CardHeader><CardTitle>Agent providers</CardTitle><CardDescription>Assign connections, then open the agent preview for a conversation.</CardDescription></CardHeader>
      <CardContent><form className="grid gap-3" onSubmit={(e) => { e.preventDefault(); void perform(() => saveAgentConnections(agentId, binding), "Agent connections saved"); }}>
        <label className="text-xs">Agent<select className={selectClass} disabled={busy} value={agentId} onChange={(e) => setAgentId(e.target.value)}><option value="">Choose agent</option>{agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}</select></label>
        {(["llm", "speech"] as const).map((providerKind) => <label className="text-xs" key={providerKind}>{providerKind === "llm" ? "LLM connection" : "Speech recognition (Deepgram)"}<select className={selectClass} disabled={!agentId || bindingLoading || busy} value={binding[`${providerKind}_connection_id`] ?? ""} onChange={(e) => setBinding((prev) => ({ ...prev, [`${providerKind}_connection_id`]: e.target.value || null }))}><option value="">Unassigned</option>{connections.filter((record) => record.kind === providerKind).map((record) => <option key={record.id} value={record.id}>{record.name} ({record.status})</option>)}</select></label>)}
        <label className="text-xs">Browser Voice synthesis
          <select className={selectClass} disabled={!agentId || bindingLoading || busy}
            value={binding.tts_connection_id ?? ""}
            onChange={(event) => setBinding((prev) => ({ ...prev, tts_connection_id: event.target.value || null }))}>
            <option value="">Use Deepgram (default)</option>
            {binding.tts_connection_id && !previewTts.some((record) => record.id === binding.tts_connection_id) &&
              <option value={binding.tts_connection_id}>Current ElevenLabs connection is unavailable</option>}
            {previewTts.map((record) => <option key={record.id} value={record.id}>{record.name} ({record.voice})</option>)}
          </select>
        </label>
        <p className="text-xs text-muted-foreground">
          ElevenLabs needs a Deepgram recognition connection. This override applies only to private Browser Voice Preview, not phone calls or public widgets.
        </p>
        <div><Button type="submit" disabled={!agentId || busy || bindingLoading || (!!binding.tts_connection_id && !binding.speech_connection_id)}>Save agent providers</Button></div>
      </form></CardContent>
    </Card>
  </div>;
}
