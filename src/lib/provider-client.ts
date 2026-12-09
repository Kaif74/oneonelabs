import { request } from "./oneone-api";

export interface ProviderConnection {
  id: string;
  name: string;
  kind: "llm" | "speech";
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
  kind: "llm" | "speech";
  endpoint: string;
  models: string[];
  docs_url: string | null;
  // False for generic allowlisted hosts whose endpoint may need a path prefix.
  known: boolean;
}

export interface ProviderCatalog {
  providers: ProviderCatalogEntry[];
  allow_custom: boolean;
}

export const GROQ_ENDPOINT = "https://api.groq.com/openai/v1";
export const DEEPGRAM_ENDPOINT = "https://api.deepgram.com";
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
export const testProviderConnection = (id: string) =>
  request<ProviderConnection>(`${base}/${encodeURIComponent(id)}/test`, { method: "POST" });
export const rotateProviderConnection = (id: string, api_key: string) =>
  request<ProviderConnection>(`${base}/${encodeURIComponent(id)}/rotate`, { method: "POST", body: { api_key } });
export const getAgentConnections = (id: string) =>
  request<AgentConnections>(`${base}/agents/${encodeURIComponent(id)}`);
export const saveAgentConnections = (id: string, body: AgentConnections) =>
  request<AgentConnections>(`${base}/agents/${encodeURIComponent(id)}`, { method: "PUT", body });
