import { ApiError, request } from "./oneone-api";
import type { AuthSession } from "./auth-types";

export interface ProviderConnection {
  id: string;
  name: string;
  kind: "llm" | "speech" | "tts";
  endpoint: string;
  model: string;
  voice: string;
  has_credentials: boolean;
  status: string;
  updated_at: string;
}

export interface AgentConnections {
  llm_connection_id: string | null;
  speech_connection_id: string | null;
  tts_connection_id?: string | null;
}

export interface ModelOption {
  id: string;
  name: string;
}

export interface ProviderModelCatalog {
  llm: ModelOption[];
  stt: ModelOption[];
  tts: ModelOption[];
}

export interface ProviderCatalogEntry {
  id: string;
  label: string;
  kind: "llm" | "speech" | "tts";
  endpoint: string;
  models: string[];
  docs_url: string | null;
  // False for generic allowlisted hosts whose endpoint may need a path prefix.
  known: boolean;
  // Missing on older API deployments; do not offer inference verification.
  verify_and_connect?: boolean;
  default_model?: string | null;
}

export interface ProviderCatalog {
  providers: ProviderCatalogEntry[];
  allow_custom: boolean;
}

export type VerifiablePreset = ProviderCatalogEntry & { id: "groq" | "elevenlabs"; default_model: string };

export function canUseProviderSetup(session?: Pick<AuthSession, "authMode" | "role"> | null): boolean {
  return session?.authMode === "session" && (session.role === "owner" || session.role === "admin");
}

export function isVerifiablePreset(entry?: ProviderCatalogEntry): entry is VerifiablePreset {
  return !!entry && entry.known === true &&
    entry.verify_and_connect === true &&
    ((entry.id === "groq" && entry.kind === "llm") ||
      (entry.id === "elevenlabs" && entry.kind === "tts" && entry.endpoint === ELEVENLABS_ENDPOINT)) &&
    typeof entry.default_model === "string" && entry.default_model.trim().length > 0 &&
    Array.isArray(entry.models) && entry.models.includes(entry.default_model);
}

type VerifyConnectionResult = {
  connection: ProviderConnection;
  verification:
    | { state: "verified"; capability: "llm"; mode: "inference"; model: string }
    | { state: "verified"; capability: "tts"; mode: "voice_metadata"; model: string; voice: string };
};

export function verificationErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    // Use only the known code, never an upstream body/message from an action
    // that handled a secret. A browser timeout may hide a committed save.
    switch (error.code) {
      case "provider_auth_rejected": return "The provider rejected this key. Paste a valid key with access to this model.";
      case "provider_model_unavailable": return "This key cannot use the selected model. Choose a model your provider project can access.";
      case "provider_voice_unavailable": return "This key cannot access that voice ID. Check the ID and ElevenLabs key permissions.";
      case "provider_model_unsupported": return "This model is not available for verification. Choose a listed model or refresh the provider list.";
      case "provider_rate_limited": return "The provider limited the request. Check your provider quota and try again.";
      case "provider_unavailable":
      case "provider_invalid_response": return "The provider did not return a usable response. Check its status and try again.";
      case "provider_timeout": return "The provider took too long to respond. Try again in a moment.";
      case "provider_disabled": return "Verification is not enabled for this provider. Refresh the provider list or choose another preset.";
      case "verification_unavailable": return "OneOne could not complete the verification or save the connection. Try again later or ask an admin to check the setup.";
      case "verification_busy": return "Too many verification checks are running. Try again in a moment.";
      case "verification_request_too_large": return "This setup request was too large. Check the key and connection name, then try again.";
      case "verification_request_timeout": return "OneOne did not receive the setup request in time. Try again.";
      case "verification_interrupted": return "The setup request was interrupted before verification. Try again.";
    }
    if (error.status === 401 || error.status === 403) {
      return "Only signed-in workspace owners and admins can connect providers. Check your access and try again.";
    }
    if (error.status === 422) return "Check the API key and model, then try again.";
    if (error.status === 404 || error.status === 405) return "Verification is unavailable. Refresh the provider list and try again.";
  }
  return "Could not confirm the connection. Refresh this page and check your saved connections before retrying.";
}

export const GROQ_ENDPOINT = "https://api.groq.com/openai/v1";
export const DEEPGRAM_ENDPOINT = "https://api.deepgram.com";
export const ELEVENLABS_ENDPOINT = "https://api.elevenlabs.io";
export const ELEVENLABS_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb";
const base = "/provider-connections";
export const getProviderCatalog = () =>
  request<ProviderCatalog>(`${base}/catalog`);
export const previewProviderModels = (provider: "deepgram" | "groq", api_key: string) =>
  request<ProviderModelCatalog>(`${base}/model-catalog`, {
    method: "POST",
    body: { provider, api_key },
  });
export const listConnectionModels = (id: string) =>
  request<ProviderModelCatalog>(`${base}/${encodeURIComponent(id)}/models`);
export const saveConnectionModels = (id: string, model: string, voice?: string) =>
  request<ProviderConnection>(`${base}/${encodeURIComponent(id)}/models`, {
    method: "PATCH",
    body: { model, voice },
  });
export const listProviderConnections = () => request<ProviderConnection[]>(base);
export const createProviderConnection = (body: {
  name: string; kind: "llm" | "speech"; endpoint: string; model: string; voice: string; api_key: string;
}) => request<ProviderConnection>(base, { method: "POST", body });
export async function verifyAndConnectProvider(
  preset: VerifiablePreset,
  api_key: string,
  options: { model?: string; name?: string; voice?: string },
): Promise<VerifyConnectionResult> {
  // Pin even the displayed catalog default. A server rollout could select a
  // different default between the catalog read and the billed verification.
  const expectedModel = options.model?.trim() || preset.default_model;
  if (!preset.models.includes(expectedModel)) {
    throw new ApiError("Model is not in the verified catalog", 422, "provider_model_unsupported");
  }
  const expectedVoice = preset.id === "elevenlabs"
    ? options.voice?.trim() || ELEVENLABS_DEFAULT_VOICE
    : undefined;
  const result = await request<VerifyConnectionResult | null>(`${base}/verify-and-connect`, {
    method: "POST",
    body: { provider: preset.id, api_key, model: expectedModel, name: options.name, voice: expectedVoice },
  });
  const verification = result?.verification;
  const connection = result?.connection;
  const matchesProbe = expectedVoice
    ? verification?.capability === "tts" && verification.mode === "voice_metadata" &&
      verification.voice === expectedVoice && connection?.voice === expectedVoice
    : verification?.capability === "llm" && verification.mode === "inference";
  if (verification?.state !== "verified" || !matchesProbe || verification.model !== expectedModel ||
    !connection || typeof connection.id !== "string" || !connection.id ||
    connection.kind !== preset.kind || connection.model !== expectedModel ||
    connection.endpoint !== preset.endpoint || connection.has_credentials !== true) {
    throw new ApiError("Verification could not be confirmed", 0);
  }
  return { connection, verification };
}
export const testProviderConnection = (id: string) =>
  request<ProviderConnection>(`${base}/${encodeURIComponent(id)}/test`, { method: "POST" });
export const rotateProviderConnection = (id: string, api_key: string) =>
  request<ProviderConnection>(`${base}/${encodeURIComponent(id)}/rotate`, { method: "POST", body: { api_key } });
export const getAgentConnections = (id: string) =>
  request<AgentConnections>(`${base}/agents/${encodeURIComponent(id)}`);
export const saveAgentConnections = (id: string, body: AgentConnections) =>
  request<AgentConnections>(`${base}/agents/${encodeURIComponent(id)}`, { method: "PUT", body });
