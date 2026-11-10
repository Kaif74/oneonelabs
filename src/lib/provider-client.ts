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

const base = "/provider-connections";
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
