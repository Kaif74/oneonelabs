import type {
  Agent,
  AgentColor,
  AgentStatus,
  Channel,
  Conversation,
  KnowledgeDocument,
  PhoneCall,
  PhoneNumber,
  Sentiment,
  TelephonyCarrier,
  TelephonyStats,
  Tool,
  TranscriptItem,
} from "./types";
import {
  agents as mockAgents,
  conversations as mockConversations,
  knowledgeDocuments as mockKnowledgeDocuments,
  phoneCalls as mockPhoneCalls,
  phoneNumbers as mockPhoneNumbers,
  telephonyCarriers as mockTelephonyCarriers,
  telephonyStats as mockTelephonyStats,
  tools as mockTools,
} from "./mock-data";

const API_BASE = (
  process.env.NEXT_PUBLIC_ONEONE_API_URL ??
  process.env.ONEONE_API_URL ??
  "http://localhost:8000/api/v1"
).replace(/\/$/, "");

const REQUEST_TIMEOUT_MS = 1500;

interface ApiAgentMetrics {
  conversations: number;
  conversations_change: number;
  success_rate: number;
  avg_duration_sec: number;
  total_cost: number;
  avg_cost: number;
  llm_cost: number;
  csat: number;
}

interface ApiAgent {
  id: string;
  name: string;
  description: string;
  initials: string;
  color: string;
  status: string;
  voice_id: string;
  voice_name: string;
  llm_provider: string;
  llm_model: string;
  language: string;
  tags: string[];
  first_message: string;
  system_prompt: string;
  metrics: ApiAgentMetrics;
  setup: Agent["setup"];
  updated_at: string;
}

interface ApiTranscriptItem {
  id: string;
  role: TranscriptItem["role"];
  text: string;
  time: string;
  tool_name: string | null;
  tool_status: "success" | "error" | "pending" | null;
  latency_ms: number | null;
}

interface ApiConversation {
  id: string;
  agent_id: string;
  agent_name: string;
  user_name: string;
  user_email: string;
  channel: string;
  outcome: string;
  sentiment: string;
  duration_sec: number;
  cost: number;
  llm_cost: number;
  started_at: string;
  summary: string;
  tags: string[];
  score: number;
  transcript: ApiTranscriptItem[];
  evaluation: {
    task_completion: number;
    tone: number;
    accuracy: number;
  };
}

interface ApiList<T> {
  items: T[];
}

interface ApiKnowledgeDocument {
  id: string;
  name: string;
  type: string;
  size_bytes: number;
  chunks_count: number;
  tokens_count: number;
  status: string;
  agent_names: string[];
  updated_at: string;
}

interface ApiTool {
  id: string;
  name: string;
  kind: string;
  method: string;
  endpoint: string;
  description: string;
  parameters: Record<string, unknown>;
  status: string;
  usage_count: number;
}

interface ApiPhoneNumber {
  id: string;
  number: string;
  label: string;
  provider: string;
  region: string;
  agent_id: string | null;
  agent_name: string | null;
  status: string;
  inbound: number;
  monthly_cost: number;
  sip_uri: string;
  sip_username: string;
  has_sip_secret: boolean;
  recording_enabled: boolean;
  consent_message: string;
  carrier_config: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

interface ApiCall {
  id: string;
  phone_number_id: string;
  phone_number: string;
  agent_id: string | null;
  agent_name: string | null;
  direction: string;
  from_number: string;
  to_number: string;
  status: string;
  outcome: string;
  sentiment: string;
  duration_sec: number;
  cost: number;
  summary: string;
  recording_url: string;
  conversation_id: string | null;
  started_at: string;
}

interface ApiTelephonyStats {
  numbers: number;
  active: number;
  paused: number;
  provisioning: number;
  inbound_7d: number;
  outbound_7d: number;
  calls_logged: number;
  connect_rate: number;
  avg_duration_sec: number;
  total_cost: number;
}

interface ApiTelephonyCarrier {
  provider: string;
  mode: string;
  connected: boolean;
  numbers: number;
  detail: string;
}

const AGENT_COLORS: AgentColor[] = ["amber", "violet", "emerald", "blue", "rose", "stone"];
const AGENT_STATUSES: AgentStatus[] = ["active", "draft", "paused"];
const CHANNELS: Channel[] = ["Web", "Phone", "WhatsApp", "SMS", "Slack"];
const SENTIMENTS: Sentiment[] = ["positive", "neutral", "negative"];

function oneOf<T extends string>(values: readonly T[], value: string, fallback: T): T {
  return values.includes(value as T) ? (value as T) : fallback;
}

async function apiGet<T>(path: string): Promise<T | null> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      cache: "no-store",
      signal: controller.signal,
    });
    if (!response.ok) return null;
    return (await response.json()) as T;
  } catch {
    return null;
  } finally {
    clearTimeout(timeout);
  }
}

async function apiSend<T>(
  path: string,
  method: "POST" | "PATCH" | "PUT" | "DELETE",
  body?: unknown
): Promise<T | null> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method,
      cache: "no-store",
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
    if (!response.ok) return null;
    if (response.status === 204) return {} as T;
    return (await response.json()) as T;
  } catch {
    return null;
  } finally {
    clearTimeout(timeout);
  }
}

function relativeTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "recently";
  const minutes = Math.max(0, Math.round((Date.now() - date.getTime()) / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.round(hours / 24);
  if (days === 1) return "yesterday";
  if (days < 7) return `${days} days ago`;
  return date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

function ensureUtc(iso: string): string {
  if (!iso) return iso;
  return /(?:Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`;
}

function conversationStartedAt(iso: string): Pick<Conversation, "startedAt" | "dateGroup"> {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return { startedAt: "Recently", dateGroup: "Earlier" };
  }
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startOfDate = new Date(
    date.getFullYear(),
    date.getMonth(),
    date.getDate()
  ).getTime();
  const dayDiff = Math.round((startOfToday - startOfDate) / 86_400_000);
  const dateGroup: Conversation["dateGroup"] =
    dayDiff <= 0 ? "Today" : dayDiff === 1 ? "Yesterday" : "Earlier";
  const time = date.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  if (dateGroup === "Earlier") {
    const day = date.toLocaleDateString("en-US", { month: "short", day: "numeric" });
    return { startedAt: `${day}, ${time}`, dateGroup };
  }
  return { startedAt: `${dateGroup}, ${time}`, dateGroup };
}

function formatBytes(bytes: number): string {
  if (bytes >= 1_000_000) return `${(bytes / 1_000_000).toFixed(1)} MB`;
  if (bytes >= 1_000) return `${Math.round(bytes / 1_000)} KB`;
  return `${bytes} B`;
}

function mapKnowledgeDocument(document: ApiKnowledgeDocument): KnowledgeDocument {
  return {
    id: document.id,
    name: document.name,
    type: oneOf(
      ["PDF", "URL", "CSV", "Markdown", "Text", "HTML"] as const,
      document.type,
      "Text"
    ),
    size: formatBytes(document.size_bytes),
    chunks: document.chunks_count,
    tokens: `${(document.tokens_count / 1000).toFixed(1)}k`,
    status: oneOf(["indexed", "processing", "failed"] as const, document.status, "processing"),
    updatedAt: relativeTime(document.updated_at),
    usedBy: document.agent_names.length ? document.agent_names.join(", ") : "All agents",
  };
}

function mapTool(tool: ApiTool): Tool {
  return {
    id: tool.id,
    name: tool.name,
    kind: tool.kind === "system" ? "system" : "webhook",
    method: oneOf(
      ["GET", "POST", "PUT", "PATCH", "DELETE", "-"] as const,
      tool.method,
      "-"
    ),
    endpoint: tool.endpoint,
    description: tool.description,
    usage: tool.usage_count,
    status: tool.status === "error" ? "error" : "ready",
    ...(tool.parameters && Object.keys(tool.parameters).length
      ? { schema: JSON.stringify(tool.parameters, null, 2) }
      : {}),
  };
}

function mapPhoneNumber(number: ApiPhoneNumber): PhoneNumber {
  return {
    id: number.id,
    number: number.number,
    label: number.label,
    provider: oneOf(["Twilio", "Telnyx", "SIP trunk"] as const, number.provider, "Twilio"),
    region: number.region,
    agentId: number.agent_id,
    agentName: number.agent_name,
    status: oneOf(
      ["active", "paused", "provisioning"] as const,
      number.status,
      "provisioning"
    ),
    inbound: number.inbound,
    monthly: number.monthly_cost > 0 ? `$${number.monthly_cost.toFixed(2)} / mo` : "-",
  };
}

function mapCall(call: ApiCall): PhoneCall {
  return {
    id: call.id,
    phoneNumberId: call.phone_number_id,
    phoneNumber: call.phone_number,
    agentId: call.agent_id,
    agentName: call.agent_name,
    direction: call.direction === "outbound" ? "outbound" : "inbound",
    fromNumber: call.from_number,
    toNumber: call.to_number,
    status: oneOf(
      ["in_progress", "completed", "missed", "voicemail", "failed"] as const,
      call.status,
      "completed"
    ),
    outcome: call.outcome,
    sentiment: oneOf(SENTIMENTS, call.sentiment, "neutral"),
    durationSec: call.duration_sec,
    cost: call.cost,
    summary: call.summary,
    recordingUrl: call.recording_url,
    conversationId: call.conversation_id,
    startedAt: ensureUtc(call.started_at),
  };
}

function mapAgent(agent: ApiAgent): Agent {
  return {
    id: agent.id,
    name: agent.name,
    description: agent.description,
    initials: agent.initials,
    color: oneOf(AGENT_COLORS, agent.color, "stone"),
    status: oneOf(AGENT_STATUSES, agent.status, "draft"),
    updatedAt: relativeTime(agent.updated_at),
    voiceId: agent.voice_id,
    voiceName: agent.voice_name,
    llmProvider: agent.llm_provider,
    llmModel: agent.llm_model,
    language: agent.language,
    tags: agent.tags,
    firstMessage: agent.first_message,
    systemPrompt: agent.system_prompt,
    metrics: {
      conversations: agent.metrics.conversations,
      conversationsChange: agent.metrics.conversations_change,
      successRate: agent.metrics.success_rate,
      avgDurationSec: agent.metrics.avg_duration_sec,
      totalCost: agent.metrics.total_cost,
      avgCost: agent.metrics.avg_cost,
      llmCost: agent.metrics.llm_cost,
      csat: agent.metrics.csat,
    },
    setup: agent.setup,
  };
}

function mapTranscriptItem(item: ApiTranscriptItem): TranscriptItem {
  return {
    id: item.id,
    role: item.role,
    text: item.text,
    time: item.time,
    ...(item.tool_name ? { toolName: item.tool_name } : {}),
    ...(item.tool_status ? { toolStatus: item.tool_status } : {}),
    ...(item.latency_ms != null ? { latencyMs: item.latency_ms } : {}),
  };
}

function mapConversation(conversation: ApiConversation): Conversation {
  return {
    id: conversation.id,
    agentId: conversation.agent_id,
    agentName: conversation.agent_name,
    userName: conversation.user_name,
    userEmail: conversation.user_email,
    channel: oneOf(CHANNELS, conversation.channel, "Web"),
    outcome: conversation.outcome,
    sentiment: oneOf(SENTIMENTS, conversation.sentiment, "neutral"),
    durationSec: conversation.duration_sec,
    cost: conversation.cost,
    llmCost: conversation.llm_cost,
    ...conversationStartedAt(conversation.started_at),
    summary: conversation.summary,
    tags: conversation.tags,
    score: conversation.score,
    transcript: conversation.transcript.map(mapTranscriptItem),
    evaluation: {
      taskCompletion: conversation.evaluation.task_completion,
      tone: conversation.evaluation.tone,
      accuracy: conversation.evaluation.accuracy,
    },
  };
}

export async function listAgents(): Promise<Agent[]> {
  const data = await apiGet<ApiList<ApiAgent>>("/agents?limit=100");
  if (!data) return mockAgents;
  return data.items.map(mapAgent);
}

export async function listConversations(agentId?: string): Promise<Conversation[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiConversation>>(`/conversations?${query}`);
  if (!data) {
    return agentId
      ? mockConversations.filter((conversation) => conversation.agentId === agentId)
      : mockConversations;
  }
  return data.items
    .filter((conversation) => !conversation.tags.includes("preview"))
    .map(mapConversation);
}

export async function getAgentFromApi(agentId: string): Promise<Agent | null> {
  const data = await apiGet<ApiAgent>(`/agents/${encodeURIComponent(agentId)}`);
  if (!data) return null;
  return mapAgent(data);
}

export async function listKnowledgeDocuments(agentId?: string): Promise<KnowledgeDocument[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiKnowledgeDocument>>(
    `/knowledge/documents?${query}`
  );
  if (!data) return mockKnowledgeDocuments;
  return data.items.map(mapKnowledgeDocument);
}

export async function listTools(agentId?: string): Promise<Tool[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiTool>>(`/tools?${query}`);
  if (!data) return mockTools;
  return data.items.map(mapTool);
}

export async function listPhoneNumbers(agentId?: string): Promise<PhoneNumber[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiPhoneNumber>>(`/telephony/numbers?${query}`);
  if (!data) {
    return agentId
      ? mockPhoneNumbers.filter((number) => number.agentId === agentId)
      : mockPhoneNumbers;
  }
  return data.items.map(mapPhoneNumber);
}

export async function listPhoneCalls(
  limit = 8,
  agentId?: string
): Promise<PhoneCall[]> {
  const query = new URLSearchParams({ limit: String(limit) });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiCall>>(`/telephony/calls?${query}`);
  if (!data) {
    const calls = agentId
      ? mockPhoneCalls.filter((call) => call.agentId === agentId)
      : mockPhoneCalls;
    return calls.slice(0, limit);
  }
  return data.items.map(mapCall);
}

export async function getTelephonyStats(): Promise<TelephonyStats> {
  const data = await apiGet<ApiTelephonyStats>("/telephony/stats");
  if (!data) return mockTelephonyStats;
  return {
    numbers: data.numbers,
    active: data.active,
    paused: data.paused,
    provisioning: data.provisioning,
    inbound7d: data.inbound_7d,
    outbound7d: data.outbound_7d,
    callsLogged: data.calls_logged,
    connectRate: data.connect_rate,
    avgDurationSec: data.avg_duration_sec,
    totalCost: data.total_cost,
  };
}

export async function listTelephonyCarriers(): Promise<TelephonyCarrier[]> {
  const data = await apiGet<ApiList<ApiTelephonyCarrier>>("/telephony/carriers");
  if (!data) return mockTelephonyCarriers;
  return data.items.map((carrier) => ({
    provider: oneOf(
      ["Twilio", "Telnyx", "SIP trunk"] as const,
      carrier.provider,
      "Twilio"
    ),
    mode: oneOf(["live", "byok", "demo"] as const, carrier.mode, "demo"),
    connected: carrier.connected,
    numbers: carrier.numbers,
    detail: carrier.detail,
  }));
}

export interface NewPhoneNumber {
  number: string;
  label: string;
  provider: PhoneNumber["provider"];
  region: string;
  agentId?: string | null;
  status?: PhoneNumber["status"];
  monthlyCost?: number;
  sipUri?: string;
  sipUsername?: string;
  sipSecret?: string;
  carrierConfig?: Record<string, unknown>;
}

export async function createPhoneNumber(
  input: NewPhoneNumber
): Promise<PhoneNumber | null> {
  const data = await apiSend<ApiPhoneNumber>("/telephony/numbers", "POST", {
    number: input.number,
    label: input.label,
    provider: input.provider,
    region: input.region,
    agent_id: input.agentId ?? null,
    status: input.status ?? "provisioning",
    monthly_cost: input.monthlyCost,
    sip_uri: input.sipUri,
    sip_username: input.sipUsername,
    sip_secret: input.sipSecret,
    carrier_config: input.carrierConfig,
  });
  return data ? mapPhoneNumber(data) : null;
}

export async function assignPhoneNumberAgent(
  numberId: string,
  agentId: string | null
): Promise<PhoneNumber | null> {
  const data = await apiSend<ApiPhoneNumber>(
    `/telephony/numbers/${encodeURIComponent(numberId)}/agent`,
    "PUT",
    { agent_id: agentId }
  );
  return data ? mapPhoneNumber(data) : null;
}

export async function deletePhoneNumber(numberId: string): Promise<boolean> {
  const data = await apiSend<Record<string, never>>(
    `/telephony/numbers/${encodeURIComponent(numberId)}`,
    "DELETE"
  );
  return data !== null;
}

export async function placeTestCall(numberId: string): Promise<PhoneCall | null> {
  const data = await apiSend<ApiCall>(
    `/telephony/numbers/${encodeURIComponent(numberId)}/test-call`,
    "POST",
    {}
  );
  return data ? mapCall(data) : null;
}
