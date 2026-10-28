import type {
  Agent,
  AgentAnalytics,
  AgentColor,
  AgentStatus,
  AgentTest,
  AnalyticsAgent,
  AnalyticsEvaluation,
  AnalyticsPoint,
  AnalyticsStat,
  AnalyticsSummary,
  Campaign,
  CampaignCall,
  CampaignStats,
  CampaignStatus,
  Channel,
  ChannelDeployment,
  ChannelDeploymentKind,
  ChannelDeploymentStatus,
  ChannelStats,
  Conversation,
  DncEntry,
  KnowledgeDocument,
  PhoneCall,
  PhoneNumber,
  Sentiment,
  TelephonyCarrier,
  TelephonyStats,
  TestBatchResult,
  TestCheck,
  TestRun,
  TestStats,
  Tool,
  TranscriptItem,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEventInfo,
  WebhookStats,
  WebhookTestResult,
  WorkspaceAnalytics,
} from "./types";
import {
  agents as mockAgents,
  agentTests as mockTests,
  campaignCalls as mockCampaignCalls,
  campaigns as mockCampaigns,
  campaignStats as mockCampaignStats,
  channelDeployments as mockChannelDeployments,
  channelStats as mockChannelStats,
  conversations as mockConversations,
  dncEntries as mockDncEntries,
  getAgentAnalyticsFallback,
  knowledgeDocuments as mockKnowledgeDocuments,
  phoneCalls as mockPhoneCalls,
  phoneNumbers as mockPhoneNumbers,
  telephonyCarriers as mockTelephonyCarriers,
  telephonyStats as mockTelephonyStats,
  testStats as mockTestStats,
  tools as mockTools,
  webhookDeliveries as mockWebhookDeliveries,
  webhookEndpoints as mockWebhookEndpoints,
  webhookEvents as mockWebhookEvents,
  webhookSigningSecret as mockWebhookSigningSecret,
  webhookStats as mockWebhookStats,
  workspaceAnalytics as mockWorkspaceAnalytics,
} from "./mock-data";

export const API_BASE = (
  process.env.NEXT_PUBLIC_ONEONE_API_URL ??
  process.env.ONEONE_API_URL ??
  "http://localhost:8000/api/v1"
).replace(/\/$/, "");

const REQUEST_TIMEOUT_MS = 1500;

interface ApiContext {
  baseUrl: string;
  headers: Record<string, string>;
  credentials?: RequestCredentials;
}

type ApiContextProvider = () => ApiContext | Promise<ApiContext>;

let apiContextProvider: ApiContextProvider | null = null;

export function setApiContextProvider(provider: ApiContextProvider | null) {
  apiContextProvider = provider;
}

async function resolveApiContext(): Promise<ApiContext> {
  if (apiContextProvider) {
    try {
      return await apiContextProvider();
    } catch {
      // Fall through to the direct backend when no request context exists.
    }
  }
  return { baseUrl: API_BASE, headers: {}, credentials: "include" };
}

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

interface ApiTest {
  id: string;
  agent_id: string;
  agent_name: string | null;
  name: string;
  description: string;
  type: string;
  status: string;
  pass_rate: number;
  runs: number;
  last_run_at: string | null;
  scenario: string[];
  success_criteria: string[];
  forbidden_phrases: string[];
  expected_tools: string[];
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

interface ApiTestCheck {
  label: string;
  passed: boolean;
  detail: string;
}

interface ApiTestRun {
  id: string;
  test_id: string;
  test_name: string;
  agent_id: string;
  agent_name: string | null;
  status: string;
  score: number;
  turns: number;
  latency_ms: number;
  checks: ApiTestCheck[];
  transcript: Array<{ role: string; text: string }>;
  error: string;
  started_at: string;
  completed_at: string;
  created_at: string;
}

interface ApiTestStats {
  suite: number;
  passing: number;
  failing: number;
  not_run: number;
  runs_7d: number;
  avg_pass_rate: number;
  avg_latency_ms: number;
}

interface ApiChannel {
  id: string;
  kind: string;
  name: string;
  description: string;
  status: string;
  agent_id: string | null;
  agent_name: string | null;
  conversations_24h: number;
  first_response_ms: number;
  live_since: string | null;
  uptime: number;
  error_rate: number;
  greeting: string;
  allowed_domains: string[];
  config: Record<string, unknown>;
  last_event_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ApiChannelStats {
  total: number;
  live: number;
  setup: number;
  paused: number;
  conversations_24h: number;
  avg_first_response_ms: number;
}

interface ApiCampaign {
  id: string;
  name: string;
  agent_id: string;
  agent_name: string | null;
  status: string;
  contacts: number;
  completed: number;
  connected: number;
  connect_rate: number;
  meetings_booked: number;
  start_date: string | null;
  calling_window_start: number;
  calling_window_end: number;
  max_attempts: number;
  retry_delays_minutes: number[];
  consent_confirmed: boolean;
  dnc_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ApiCampaignStats {
  total: number;
  active: number;
  scheduled: number;
  paused: number;
  draft: number;
  completed: number;
  contacts: number;
  reached: number;
  avg_connect_rate: number;
  meetings_booked: number;
  dnc_entries: number;
}

interface ApiCampaignCall {
  id: string;
  phone_number: string;
  agent_id: string | null;
  agent_name: string | null;
  to_number: string;
  status: string;
  outcome: string;
  sentiment: string;
  duration_sec: number;
  cost: number;
  started_at: string;
}

interface ApiDncEntry {
  id: number;
  phone: string;
  reason: string;
  source: string;
  created_at: string;
}

interface ApiAnalyticsStat {
  key: string;
  label: string;
  value: number;
  kind: string;
  delta: number;
  positive: boolean;
  history: number[];
}

interface ApiAnalyticsPoint {
  date: string;
  label: string;
  conversations: number;
  calls: number;
  cost: number;
  llm_cost: number;
  avg_duration_sec: number;
  success_rate: number;
  csat: number;
}

interface ApiAnalyticsOutcome {
  label: string;
  value: number;
}

interface ApiAnalyticsSentiment {
  positive: number;
  neutral: number;
  negative: number;
}

interface ApiAnalyticsTopic {
  label: string;
  count: number;
  change: number;
}

interface ApiAnalyticsEvaluation {
  id: string;
  user_name: string;
  agent_id: string;
  agent_name: string;
  outcome: string;
  sentiment: string;
  summary: string;
  score: number;
  started_at: string;
}

interface ApiAnalyticsCostSlice {
  label: string;
  value: number;
  amount: number;
}

interface ApiAnalyticsLatency {
  stt_ms: number;
  llm_ms: number;
  tts_ms: number;
  total_ms: number;
}

interface ApiAnalyticsSummary {
  conversations: number;
  conversations_change: number;
  success_rate: number;
  success_change: number;
  avg_duration_sec: number;
  duration_change: number;
  total_cost: number;
  cost_change: number;
  avg_cost: number;
  avg_cost_change: number;
  llm_cost: number;
  llm_cost_change: number;
  avg_llm_cost: number;
  avg_llm_cost_change: number;
  csat: number;
  csat_change: number;
  calls: number;
  connected_calls: number;
  connect_rate: number;
  calls_cost: number;
  active_conversations: number;
  live_agents: number;
  tests: number;
  test_pass_rate: number;
  tools: number;
  tool_error_rate: number;
  channels: number;
  channel_conversations_24h: number;
  campaigns_active: number;
  campaign_reached: number;
  campaign_meetings: number;
}

interface ApiAnalyticsAgent {
  id: string;
  name: string;
  initials: string;
  color: string;
  status: string;
  conversations: number;
  success_rate: number;
  avg_duration_sec: number;
  total_cost: number;
  avg_cost: number;
  llm_cost: number;
  csat: number;
  sentiment: ApiAnalyticsSentiment;
  trend: number[];
}

interface ApiWorkspaceAnalytics {
  days: number;
  generated_at: string;
  summary: ApiAnalyticsSummary;
  series: ApiAnalyticsPoint[];
  stats: ApiAnalyticsStat[];
  by_agent: ApiAnalyticsAgent[];
  outcomes: ApiAnalyticsOutcome[];
  sentiment: ApiAnalyticsSentiment;
  topics: ApiAnalyticsTopic[];
  evaluations: ApiAnalyticsEvaluation[];
}

interface ApiAgentAnalytics {
  days: number;
  generated_at: string;
  agent_id: string;
  agent_name: string;
  status: string;
  summary: ApiAnalyticsSummary;
  series: ApiAnalyticsPoint[];
  stats: ApiAnalyticsStat[];
  outcomes: ApiAnalyticsOutcome[];
  sentiment: ApiAnalyticsSentiment;
  topics: ApiAnalyticsTopic[];
  evaluations: ApiAnalyticsEvaluation[];
  cost_breakdown: ApiAnalyticsCostSlice[];
  latency: ApiAnalyticsLatency;
}

interface ApiWebhookEndpoint {
  id: string;
  url: string;
  description: string;
  events: string[];
  status: string;
  health: string;
  max_retries: number;
  failure_count: number;
  deliveries_7d: number;
  success_rate: number;
  last_delivery_at: string | null;
  last_error: string;
  created_at: string;
  updated_at: string;
}

interface ApiWebhookDelivery {
  id: number;
  endpoint_id: string;
  event: string;
  status: string;
  status_code: number | null;
  attempts: number;
  latency_ms: number;
  response_body: string;
  error: string;
  created_at: string;
}

interface ApiWebhookStats {
  endpoints: number;
  active: number;
  paused: number;
  failing: number;
  deliveries_7d: number;
  success_rate: number;
  last_delivery_at: string | null;
}

interface ApiWebhookEvent {
  id: string;
  label: string;
  description: string;
}

interface ApiWebhookTestResult {
  endpoint_id: string;
  delivery: ApiWebhookDelivery;
}

const AGENT_COLORS: AgentColor[] = ["amber", "violet", "emerald", "blue", "rose", "stone"];
const AGENT_STATUSES: AgentStatus[] = ["active", "draft", "paused"];
const CHANNELS: Channel[] = ["Web", "Phone", "WhatsApp", "SMS", "Slack"];
const CAMPAIGN_STATUSES: CampaignStatus[] = [
  "draft",
  "scheduled",
  "running",
  "paused",
  "completed",
];
const CHANNEL_DEPLOYMENT_KINDS: ChannelDeploymentKind[] = [
  "web",
  "phone",
  "whatsapp",
  "sms",
  "slack",
  "email",
  "telegram",
  "teams",
];
const SENTIMENTS: Sentiment[] = ["positive", "neutral", "negative"];

function oneOf<T extends string>(values: readonly T[], value: string, fallback: T): T {
  return values.includes(value as T) ? (value as T) : fallback;
}

async function apiGet<T>(path: string): Promise<T | null> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const context = await resolveApiContext();
    const response = await fetch(`${context.baseUrl}${path}`, {
      cache: "no-store",
      headers: context.headers,
      credentials: context.credentials,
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
  body?: unknown,
  timeoutMs = REQUEST_TIMEOUT_MS
): Promise<T | null> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const context = await resolveApiContext();
    const response = await fetch(`${context.baseUrl}${path}`, {
      method,
      cache: "no-store",
      headers: body
        ? { ...context.headers, "Content-Type": "application/json" }
        : context.headers,
      credentials: context.credentials,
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
    updatedAt: relativeTime(ensureUtc(document.updated_at)),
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

function mapTestCheck(check: ApiTestCheck): TestCheck {
  return {
    label: check.label,
    passed: check.passed,
    detail: check.detail,
  };
}

function mapTestRun(run: ApiTestRun): TestRun {
  return {
    id: run.id,
    testId: run.test_id,
    testName: run.test_name,
    agentId: run.agent_id,
    agentName: run.agent_name,
    status: oneOf(["passed", "failed", "error"] as const, run.status, "error"),
    score: run.score,
    turns: run.turns,
    latencyMs: run.latency_ms,
    checks: run.checks.map(mapTestCheck),
    transcript: run.transcript.map((turn) => ({
      role: oneOf(["agent", "user", "tool"] as const, turn.role, "agent"),
      text: turn.text,
    })),
    error: run.error,
    startedAt: ensureUtc(run.started_at),
    completedAt: ensureUtc(run.completed_at),
  };
}

function mapTest(test: ApiTest): AgentTest {
  const type = test.type.toLowerCase();
  return {
    id: test.id,
    agentId: test.agent_id,
    agentName: test.agent_name,
    name: test.name,
    description: test.description,
    type: type === "tool" ? "Tool" : type === "guardrail" ? "Guardrail" : "Scenario",
    status: oneOf(["passed", "failed", "not_run"] as const, test.status, "not_run"),
    passRate: test.pass_rate,
    runs: test.runs,
    lastRun: test.last_run_at ? relativeTime(ensureUtc(test.last_run_at)) : "Never",
    lastRunAt: test.last_run_at ? ensureUtc(test.last_run_at) : null,
    scenario: test.scenario,
    successCriteria: test.success_criteria,
    forbiddenPhrases: test.forbidden_phrases,
    expectedTools: test.expected_tools,
  };
}

function mockTestStatsFor(agentId?: string): TestStats {
  if (!agentId) return mockTestStats;
  const scope = mockTests.filter((test) => test.agentId === agentId);
  const evaluated = scope.filter((test) => test.runs > 0);
  return {
    suite: scope.length,
    passing: scope.filter((test) => test.status === "passed").length,
    failing: scope.filter((test) => test.status === "failed").length,
    notRun: scope.filter((test) => test.status === "not_run").length,
    runs7d: 0,
    avgPassRate: evaluated.length
      ? Math.round(
          (evaluated.reduce((sum, test) => sum + test.passRate, 0) / evaluated.length) * 10
        ) / 10
      : 0,
    avgLatencyMs: 0,
  };
}

function mapChannel(channel: ApiChannel): ChannelDeployment {
  return {
    id: channel.id,
    kind: oneOf(CHANNEL_DEPLOYMENT_KINDS, channel.kind, "web"),
    name: channel.name,
    description: channel.description,
    status: oneOf<ChannelDeploymentStatus>(
      ["live", "setup", "paused"],
      channel.status,
      "setup"
    ),
    agentId: channel.agent_id,
    agentName: channel.agent_name,
    conversations24h: channel.conversations_24h,
    firstResponseMs: channel.first_response_ms,
    liveSince: channel.live_since ? ensureUtc(channel.live_since) : null,
    uptime: channel.uptime,
    errorRate: channel.error_rate,
    greeting: channel.greeting,
    allowedDomains: channel.allowed_domains,
    config: channel.config,
    lastEventAt: channel.last_event_at ? ensureUtc(channel.last_event_at) : null,
    createdAt: ensureUtc(channel.created_at),
    updatedAt: ensureUtc(channel.updated_at),
  };
}

function mapCampaign(campaign: ApiCampaign): Campaign {
  return {
    id: campaign.id,
    name: campaign.name,
    agentId: campaign.agent_id,
    agentName: campaign.agent_name,
    status: oneOf(CAMPAIGN_STATUSES, campaign.status, "draft"),
    contacts: campaign.contacts,
    completed: campaign.completed,
    connected: campaign.connected,
    connectRate: campaign.connect_rate,
    meetingsBooked: campaign.meetings_booked,
    startDate: campaign.start_date ? ensureUtc(campaign.start_date) : null,
    callingWindowStart: campaign.calling_window_start,
    callingWindowEnd: campaign.calling_window_end,
    maxAttempts: campaign.max_attempts,
    retryDelaysMinutes: campaign.retry_delays_minutes,
    consentConfirmed: campaign.consent_confirmed,
    dncSyncedAt: campaign.dnc_synced_at ? ensureUtc(campaign.dnc_synced_at) : null,
    createdAt: ensureUtc(campaign.created_at),
    updatedAt: ensureUtc(campaign.updated_at),
  };
}

function mapCampaignCall(call: ApiCampaignCall): CampaignCall {
  return {
    id: call.id,
    phoneNumber: call.phone_number,
    agentId: call.agent_id,
    agentName: call.agent_name,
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
    startedAt: ensureUtc(call.started_at),
  };
}

function mapDncEntry(entry: ApiDncEntry): DncEntry {
  return {
    id: entry.id,
    phone: entry.phone,
    reason: entry.reason,
    source: entry.source,
    createdAt: ensureUtc(entry.created_at),
  };
}

const ANALYTICS_KINDS = [
  "count",
  "currency",
  "seconds",
  "percent",
  "rating",
] as const;

function mapAnalyticsPoint(point: ApiAnalyticsPoint): AnalyticsPoint {
  return {
    date: point.date,
    label: point.label,
    conversations: point.conversations,
    calls: point.calls,
    cost: point.cost,
    llmCost: point.llm_cost,
    avgDurationSec: point.avg_duration_sec,
    successRate: point.success_rate,
    csat: point.csat,
  };
}

function mapAnalyticsStat(stat: ApiAnalyticsStat): AnalyticsStat {
  return {
    key: stat.key,
    label: stat.label,
    value: stat.value,
    kind: oneOf(ANALYTICS_KINDS, stat.kind, "count"),
    delta: stat.delta,
    positive: stat.positive,
    history: stat.history,
  };
}

function mapAnalyticsEvaluation(
  evaluation: ApiAnalyticsEvaluation
): AnalyticsEvaluation {
  return {
    id: evaluation.id,
    userName: evaluation.user_name,
    agentId: evaluation.agent_id,
    agentName: evaluation.agent_name,
    outcome: evaluation.outcome,
    sentiment: oneOf(SENTIMENTS, evaluation.sentiment, "neutral"),
    summary: evaluation.summary,
    score: evaluation.score,
    startedAt: relativeTime(ensureUtc(evaluation.started_at)),
  };
}

function mapAnalyticsSummary(summary: ApiAnalyticsSummary): AnalyticsSummary {
  return {
    conversations: summary.conversations,
    conversationsChange: summary.conversations_change,
    successRate: summary.success_rate,
    successChange: summary.success_change,
    avgDurationSec: summary.avg_duration_sec,
    durationChange: summary.duration_change,
    totalCost: summary.total_cost,
    costChange: summary.cost_change,
    avgCost: summary.avg_cost,
    avgCostChange: summary.avg_cost_change,
    llmCost: summary.llm_cost,
    llmCostChange: summary.llm_cost_change,
    avgLlmCost: summary.avg_llm_cost,
    avgLlmCostChange: summary.avg_llm_cost_change,
    csat: summary.csat,
    csatChange: summary.csat_change,
    calls: summary.calls,
    connectedCalls: summary.connected_calls,
    connectRate: summary.connect_rate,
    callsCost: summary.calls_cost,
    activeConversations: summary.active_conversations,
    liveAgents: summary.live_agents,
    tests: summary.tests,
    testPassRate: summary.test_pass_rate,
    tools: summary.tools,
    toolErrorRate: summary.tool_error_rate,
    channels: summary.channels,
    channelConversations24h: summary.channel_conversations_24h,
    campaignsActive: summary.campaigns_active,
    campaignReached: summary.campaign_reached,
    campaignMeetings: summary.campaign_meetings,
  };
}

function mapAnalyticsAgent(agent: ApiAnalyticsAgent): AnalyticsAgent {
  return {
    id: agent.id,
    name: agent.name,
    initials: agent.initials,
    color: oneOf(AGENT_COLORS, agent.color, "stone"),
    status: oneOf(AGENT_STATUSES, agent.status, "draft"),
    conversations: agent.conversations,
    successRate: agent.success_rate,
    avgDurationSec: agent.avg_duration_sec,
    totalCost: agent.total_cost,
    avgCost: agent.avg_cost,
    llmCost: agent.llm_cost,
    csat: agent.csat,
    sentiment: agent.sentiment,
    trend: agent.trend,
  };
}

function mapWorkspaceAnalytics(
  analytics: ApiWorkspaceAnalytics
): WorkspaceAnalytics {
  return {
    days: analytics.days,
    generatedAt: relativeTime(ensureUtc(analytics.generated_at)),
    summary: mapAnalyticsSummary(analytics.summary),
    series: analytics.series.map(mapAnalyticsPoint),
    stats: analytics.stats.map(mapAnalyticsStat),
    byAgent: analytics.by_agent.map(mapAnalyticsAgent),
    outcomes: analytics.outcomes,
    sentiment: analytics.sentiment,
    topics: analytics.topics,
    evaluations: analytics.evaluations.map(mapAnalyticsEvaluation),
  };
}

function mapAgentAnalytics(analytics: ApiAgentAnalytics): AgentAnalytics {
  return {
    days: analytics.days,
    generatedAt: relativeTime(ensureUtc(analytics.generated_at)),
    summary: mapAnalyticsSummary(analytics.summary),
    series: analytics.series.map(mapAnalyticsPoint),
    stats: analytics.stats.map(mapAnalyticsStat),
    outcomes: analytics.outcomes,
    sentiment: analytics.sentiment,
    topics: analytics.topics,
    evaluations: analytics.evaluations.map(mapAnalyticsEvaluation),
    agentId: analytics.agent_id,
    agentName: analytics.agent_name,
    status: oneOf(AGENT_STATUSES, analytics.status, "draft"),
    costBreakdown: analytics.cost_breakdown.map((slice) => ({
      label: slice.label,
      value: slice.value,
      amount: slice.amount,
    })),
    latency: {
      sttMs: analytics.latency.stt_ms,
      llmMs: analytics.latency.llm_ms,
      ttsMs: analytics.latency.tts_ms,
      totalMs: analytics.latency.total_ms,
    },
  };
}

function mapWebhookEndpoint(endpoint: ApiWebhookEndpoint): WebhookEndpoint {
  return {
    id: endpoint.id,
    url: endpoint.url,
    description: endpoint.description,
    events: endpoint.events,
    status: endpoint.status === "paused" ? "paused" : "active",
    health: endpoint.health === "failing" ? "failing" : "healthy",
    maxRetries: endpoint.max_retries,
    failureCount: endpoint.failure_count,
    deliveries7d: endpoint.deliveries_7d,
    successRate: endpoint.success_rate,
    lastDeliveryAt: endpoint.last_delivery_at
      ? relativeTime(ensureUtc(endpoint.last_delivery_at))
      : null,
    lastError: endpoint.last_error,
    createdAt: relativeTime(ensureUtc(endpoint.created_at)),
    updatedAt: relativeTime(ensureUtc(endpoint.updated_at)),
  };
}

function mapWebhookDelivery(delivery: ApiWebhookDelivery): WebhookDelivery {
  return {
    id: delivery.id,
    endpointId: delivery.endpoint_id,
    event: delivery.event,
    status: delivery.status === "success" ? "success" : "failed",
    statusCode: delivery.status_code,
    attempts: delivery.attempts,
    latencyMs: delivery.latency_ms,
    responseBody: delivery.response_body,
    error: delivery.error,
    createdAt: relativeTime(ensureUtc(delivery.created_at)),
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
    updatedAt: relativeTime(ensureUtc(agent.updated_at)),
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

export async function listTests(agentId?: string): Promise<AgentTest[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiTest>>(`/tests?${query}`);
  if (!data) {
    return agentId ? mockTests.filter((test) => test.agentId === agentId) : mockTests;
  }
  return data.items.map(mapTest);
}

export async function getTestStats(agentId?: string): Promise<TestStats> {
  const query = new URLSearchParams();
  if (agentId) query.set("agent_id", agentId);
  const suffix = query.toString() ? `?${query}` : "";
  const data = await apiGet<ApiTestStats>(`/tests/stats${suffix}`);
  if (!data) return mockTestStatsFor(agentId);
  return {
    suite: data.suite,
    passing: data.passing,
    failing: data.failing,
    notRun: data.not_run,
    runs7d: data.runs_7d,
    avgPassRate: data.avg_pass_rate,
    avgLatencyMs: data.avg_latency_ms,
  };
}

export interface NewAgentTest {
  id?: string;
  agentId: string;
  name: string;
  description?: string;
  type: AgentTest["type"];
  scenario: string[];
  successCriteria?: string[];
  forbiddenPhrases?: string[];
  expectedTools?: string[];
  enabled?: boolean;
}

export async function createAgentTest(input: NewAgentTest): Promise<AgentTest | null> {
  const data = await apiSend<ApiTest>("/tests", "POST", {
    ...(input.id ? { id: input.id } : {}),
    agent_id: input.agentId,
    name: input.name,
    description: input.description ?? "",
    type: input.type.toLowerCase(),
    scenario: input.scenario,
    success_criteria: input.successCriteria ?? [],
    forbidden_phrases: input.forbiddenPhrases ?? [],
    expected_tools: input.expectedTools ?? [],
    enabled: input.enabled ?? true,
  });
  return data ? mapTest(data) : null;
}

export async function runAgentTest(testId: string): Promise<TestRun | null> {
  const data = await apiSend<ApiTestRun>(
    `/tests/${encodeURIComponent(testId)}/run`,
    "POST",
    {},
    30_000
  );
  return data ? mapTestRun(data) : null;
}

export interface RunTestBatchInput {
  agentId?: string;
  type?: AgentTest["type"];
  onlyFailing?: boolean;
}

export async function runAgentTestBatch(
  input: RunTestBatchInput = {}
): Promise<TestBatchResult | null> {
  const data = await apiSend<{
    runs: ApiTestRun[];
    total: number;
    passed: number;
    failed: number;
    took_ms: number;
  }>("/tests/run", "POST", {
    agent_id: input.agentId ?? null,
    type: input.type ? input.type.toLowerCase() : null,
    only_failing: input.onlyFailing ?? true,
  }, 60_000);
  if (!data) return null;
  return {
    runs: data.runs.map(mapTestRun),
    total: data.total,
    passed: data.passed,
    failed: data.failed,
    tookMs: data.took_ms,
  };
}

export async function listTestRuns(testId: string, limit = 1): Promise<TestRun[]> {
  const query = new URLSearchParams({ test_id: testId, limit: String(limit) });
  const data = await apiGet<ApiList<ApiTestRun>>(`/tests/runs?${query}`);
  return data ? data.items.map(mapTestRun) : [];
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

function mockChannelsFor(agentId?: string): ChannelDeployment[] {
  if (!agentId) return mockChannelDeployments;
  return mockChannelDeployments.filter((channel) => channel.agentId === agentId);
}

export async function listChannels(agentId?: string): Promise<ChannelDeployment[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiChannel>>(`/channels?${query}`);
  if (!data) return mockChannelsFor(agentId);
  return data.items.map(mapChannel);
}

export async function getChannelStats(): Promise<ChannelStats> {
  const data = await apiGet<ApiChannelStats>("/channels/stats");
  if (!data) return mockChannelStats;
  return {
    total: data.total,
    live: data.live,
    setup: data.setup,
    paused: data.paused,
    conversations24h: data.conversations_24h,
    avgFirstResponseMs: data.avg_first_response_ms,
  };
}

export interface NewChannelDeployment {
  id?: string;
  kind: ChannelDeploymentKind;
  name: string;
  description?: string;
  status?: ChannelDeploymentStatus;
  agentId?: string | null;
  greeting?: string;
  allowedDomains?: string[];
  config?: Record<string, unknown>;
}

export async function createChannel(
  input: NewChannelDeployment
): Promise<ChannelDeployment | null> {
  const data = await apiSend<ApiChannel>("/channels", "POST", {
    ...(input.id ? { id: input.id } : {}),
    kind: input.kind,
    name: input.name,
    description: input.description ?? "",
    status: input.status ?? "setup",
    agent_id: input.agentId ?? null,
    greeting: input.greeting ?? "",
    allowed_domains: input.allowedDomains ?? [],
    config: input.config ?? {},
  });
  return data ? mapChannel(data) : null;
}

export interface ChannelPatch {
  name?: string;
  description?: string;
  status?: ChannelDeploymentStatus;
  agentId?: string | null;
  greeting?: string;
  allowedDomains?: string[];
  config?: Record<string, unknown>;
  uptime?: number;
  errorRate?: number;
}

export async function updateChannel(
  channelId: string,
  patch: ChannelPatch
): Promise<ChannelDeployment | null> {
  const body: Record<string, unknown> = {};
  if (patch.name !== undefined) body.name = patch.name;
  if (patch.description !== undefined) body.description = patch.description;
  if (patch.status !== undefined) body.status = patch.status;
  if ("agentId" in patch) body.agent_id = patch.agentId ?? null;
  if (patch.greeting !== undefined) body.greeting = patch.greeting;
  if (patch.allowedDomains !== undefined) body.allowed_domains = patch.allowedDomains;
  if (patch.config !== undefined) body.config = patch.config;
  if (patch.uptime !== undefined) body.uptime = patch.uptime;
  if (patch.errorRate !== undefined) body.error_rate = patch.errorRate;
  const data = await apiSend<ApiChannel>(
    `/channels/${encodeURIComponent(channelId)}`,
    "PATCH",
    body
  );
  return data ? mapChannel(data) : null;
}

export async function deleteChannel(channelId: string): Promise<boolean> {
  const data = await apiSend<Record<string, never>>(
    `/channels/${encodeURIComponent(channelId)}`,
    "DELETE"
  );
  return data !== null;
}

export async function listCampaigns(): Promise<Campaign[]> {
  const data = await apiGet<ApiList<ApiCampaign>>("/campaigns?limit=100");
  if (!data) return mockCampaigns;
  return data.items.map(mapCampaign);
}

export async function getCampaignStats(): Promise<CampaignStats> {
  const data = await apiGet<ApiCampaignStats>("/campaigns/stats");
  if (!data) return mockCampaignStats;
  return {
    total: data.total,
    active: data.active,
    scheduled: data.scheduled,
    paused: data.paused,
    draft: data.draft,
    completed: data.completed,
    contacts: data.contacts,
    reached: data.reached,
    avgConnectRate: data.avg_connect_rate,
    meetingsBooked: data.meetings_booked,
    dncEntries: data.dnc_entries,
  };
}

export interface NewCampaign {
  id?: string;
  name: string;
  agentId: string;
  status?: CampaignStatus;
  contacts?: number;
  startDate?: string | null;
  callingWindowStart?: number;
  callingWindowEnd?: number;
  maxAttempts?: number;
  retryDelaysMinutes?: number[];
  consentConfirmed?: boolean;
}

export async function createCampaign(
  input: NewCampaign
): Promise<Campaign | null> {
  const data = await apiSend<ApiCampaign>("/campaigns", "POST", {
    ...(input.id ? { id: input.id } : {}),
    name: input.name,
    agent_id: input.agentId,
    status: input.status ?? "draft",
    contacts: input.contacts ?? 0,
    start_date: input.startDate ?? null,
    calling_window_start: input.callingWindowStart ?? 9,
    calling_window_end: input.callingWindowEnd ?? 17,
    max_attempts: input.maxAttempts ?? 3,
    ...(input.retryDelaysMinutes
      ? { retry_delays_minutes: input.retryDelaysMinutes }
      : {}),
    consent_confirmed: input.consentConfirmed ?? true,
  });
  return data ? mapCampaign(data) : null;
}

export interface CampaignPatch {
  name?: string;
  agentId?: string;
  status?: CampaignStatus;
  contacts?: number;
  startDate?: string | null;
  callingWindowStart?: number;
  callingWindowEnd?: number;
  maxAttempts?: number;
  retryDelaysMinutes?: number[];
  consentConfirmed?: boolean;
}

export async function updateCampaign(
  campaignId: string,
  patch: CampaignPatch
): Promise<Campaign | null> {
  const body: Record<string, unknown> = {};
  if (patch.name !== undefined) body.name = patch.name;
  if (patch.agentId !== undefined) body.agent_id = patch.agentId;
  if (patch.status !== undefined) body.status = patch.status;
  if (patch.contacts !== undefined) body.contacts = patch.contacts;
  if ("startDate" in patch) body.start_date = patch.startDate ?? null;
  if (patch.callingWindowStart !== undefined)
    body.calling_window_start = patch.callingWindowStart;
  if (patch.callingWindowEnd !== undefined)
    body.calling_window_end = patch.callingWindowEnd;
  if (patch.maxAttempts !== undefined) body.max_attempts = patch.maxAttempts;
  if (patch.retryDelaysMinutes !== undefined)
    body.retry_delays_minutes = patch.retryDelaysMinutes;
  if (patch.consentConfirmed !== undefined)
    body.consent_confirmed = patch.consentConfirmed;
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}`,
    "PATCH",
    body
  );
  return data ? mapCampaign(data) : null;
}

export async function deleteCampaign(campaignId: string): Promise<boolean> {
  const data = await apiSend<Record<string, never>>(
    `/campaigns/${encodeURIComponent(campaignId)}`,
    "DELETE"
  );
  return data !== null;
}

export async function pauseCampaign(campaignId: string): Promise<Campaign | null> {
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}/pause`,
    "POST",
    {}
  );
  return data ? mapCampaign(data) : null;
}

export async function resumeCampaign(campaignId: string): Promise<Campaign | null> {
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}/resume`,
    "POST",
    {}
  );
  return data ? mapCampaign(data) : null;
}

export async function duplicateCampaign(
  campaignId: string
): Promise<Campaign | null> {
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}/duplicate`,
    "POST",
    {}
  );
  return data ? mapCampaign(data) : null;
}

export interface CampaignDialResult {
  campaign: Campaign;
  call: CampaignCall;
}

export async function dialCampaign(
  campaignId: string
): Promise<CampaignDialResult | null> {
  const data = await apiSend<{
    campaign: ApiCampaign;
    call: ApiCampaignCall;
  }>(`/campaigns/${encodeURIComponent(campaignId)}/dial`, "POST", {});
  if (!data) return null;
  return {
    campaign: mapCampaign(data.campaign),
    call: mapCampaignCall(data.call),
  };
}

export async function listCampaignCalls(
  campaignId: string,
  limit = 10
): Promise<CampaignCall[]> {
  const data = await apiGet<ApiList<ApiCampaignCall>>(
    `/campaigns/${encodeURIComponent(campaignId)}/calls?limit=${limit}`
  );
  if (!data) return mockCampaignCalls;
  return data.items.map(mapCampaignCall);
}

export async function listDncEntries(): Promise<DncEntry[]> {
  const data = await apiGet<ApiList<ApiDncEntry>>("/campaigns/dnc?limit=100");
  if (!data) return mockDncEntries;
  return data.items.map(mapDncEntry);
}

export interface NewDncEntry {
  phone: string;
  reason?: string;
  source?: string;
}

export async function createDncEntry(
  input: NewDncEntry
): Promise<DncEntry | null> {
  const data = await apiSend<ApiDncEntry>("/campaigns/dnc", "POST", {
    phone: input.phone,
    reason: input.reason ?? "Requested removal",
    source: input.source ?? "Manual",
  });
  return data ? mapDncEntry(data) : null;
}

export async function deleteDncEntry(entryId: number): Promise<boolean> {
  const data = await apiSend<Record<string, never>>(
    `/campaigns/dnc/${entryId}`,
    "DELETE"
  );
  return data !== null;
}

export async function getWorkspaceAnalytics(
  days = 7
): Promise<WorkspaceAnalytics> {
  const data = await apiGet<ApiWorkspaceAnalytics>(
    `/analytics/overview?days=${days}`
  );
  return data ? mapWorkspaceAnalytics(data) : mockWorkspaceAnalytics;
}

export async function getAgentAnalytics(
  agentId: string,
  days = 7
): Promise<AgentAnalytics | null> {
  const data = await apiGet<ApiAgentAnalytics>(
    `/analytics/agents/${encodeURIComponent(agentId)}?days=${days}`
  );
  if (!data) return getAgentAnalyticsFallback(agentId);
  return mapAgentAnalytics(data);
}

export async function listAnalyticsAgents(days = 7): Promise<AnalyticsAgent[]> {
  const data = await apiGet<ApiAnalyticsAgent[]>(
    `/analytics/agents?days=${days}`
  );
  if (!data) return mockWorkspaceAnalytics.byAgent;
  return data.map(mapAnalyticsAgent);
}

export async function listWebhookEndpoints(): Promise<WebhookEndpoint[]> {
  const data = await apiGet<{ items: ApiWebhookEndpoint[]; total: number }>(
    "/webhooks"
  );
  if (!data) return mockWebhookEndpoints;
  return data.items.map(mapWebhookEndpoint);
}

export async function getWebhookStats(): Promise<WebhookStats> {
  const data = await apiGet<ApiWebhookStats>("/webhooks/stats");
  if (!data) return mockWebhookStats;
  return {
    endpoints: data.endpoints,
    active: data.active,
    paused: data.paused,
    failing: data.failing,
    deliveries7d: data.deliveries_7d,
    successRate: data.success_rate,
    lastDeliveryAt: data.last_delivery_at
      ? relativeTime(ensureUtc(data.last_delivery_at))
      : null,
  };
}

export async function listWebhookEvents(): Promise<WebhookEventInfo[]> {
  const data = await apiGet<ApiWebhookEvent[]>("/webhooks/events");
  if (!data) return mockWebhookEvents;
  return data.map((event) => ({
    id: event.id,
    label: event.label,
    description: event.description,
  }));
}

export async function getWebhookSigningSecret(): Promise<string | null> {
  const data = await apiGet<{ secret: string }>("/webhooks/signing-secret");
  return data?.secret ?? mockWebhookSigningSecret;
}

export async function rotateWebhookSigningSecret(): Promise<string | null> {
  const data = await apiSend<{ secret: string }>(
    "/webhooks/signing-secret/rotate",
    "POST",
    {}
  );
  return data?.secret ?? null;
}

export interface NewWebhookEndpoint {
  url: string;
  description?: string;
  events: string[];
  maxRetries?: number;
}

export async function createWebhookEndpoint(
  input: NewWebhookEndpoint
): Promise<WebhookEndpoint | null> {
  const data = await apiSend<ApiWebhookEndpoint>("/webhooks", "POST", {
    url: input.url,
    description: input.description ?? "",
    events: input.events,
    max_retries: input.maxRetries ?? 2,
  });
  return data ? mapWebhookEndpoint(data) : null;
}

export async function updateWebhookEndpoint(
  endpointId: string,
  patch: Partial<Pick<WebhookEndpoint, "url" | "description" | "events" | "status" | "maxRetries">>
): Promise<WebhookEndpoint | null> {
  const body: Record<string, unknown> = {};
  if (patch.url !== undefined) body.url = patch.url;
  if (patch.description !== undefined) body.description = patch.description;
  if (patch.events !== undefined) body.events = patch.events;
  if (patch.status !== undefined) body.status = patch.status;
  if (patch.maxRetries !== undefined) body.max_retries = patch.maxRetries;
  const data = await apiSend<ApiWebhookEndpoint>(
    `/webhooks/${encodeURIComponent(endpointId)}`,
    "PATCH",
    body
  );
  return data ? mapWebhookEndpoint(data) : null;
}

export async function deleteWebhookEndpoint(
  endpointId: string
): Promise<boolean> {
  const data = await apiSend<Record<string, never>>(
    `/webhooks/${encodeURIComponent(endpointId)}`,
    "DELETE"
  );
  return data !== null;
}

export async function testWebhookEndpoint(
  endpointId: string
): Promise<WebhookTestResult | null> {
  const data = await apiSend<ApiWebhookTestResult>(
    `/webhooks/${encodeURIComponent(endpointId)}/test`,
    "POST",
    {},
    10000
  );
  if (!data) return null;
  return {
    endpointId: data.endpoint_id,
    delivery: mapWebhookDelivery(data.delivery),
  };
}

export async function listWebhookDeliveries(
  endpointId: string,
  limit = 20
): Promise<WebhookDelivery[]> {
  const data = await apiGet<{ items: ApiWebhookDelivery[]; total: number }>(
    `/webhooks/${encodeURIComponent(endpointId)}/deliveries?limit=${limit}`
  );
  if (!data) {
    return mockWebhookDeliveries.filter(
      (delivery) => delivery.endpointId === endpointId
    );
  }
  return data.items.map(mapWebhookDelivery);
}
