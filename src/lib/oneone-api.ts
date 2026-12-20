import type {
  Agent,
  AgentDirectoryEntry,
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
  CampaignAttempt,
  CampaignAttemptResolution,
  CampaignCall,
  CampaignContact,
  CampaignContactImportResult,
  CampaignContactStatus,
  CampaignDispatchAccepted,
  CampaignDispatchJob,
  CampaignDispatchProgress,
  CampaignDispatchStatus,
  CampaignStats,
  CampaignStatus,
  CallRecordingState,
  CallRecordingPolicyInfo,
  CallRecordingConsentEvent,
  CallRecordingInfo,
  Channel,
  ChannelDeployment,
  ChannelDeploymentKind,
  ChannelDeploymentStatus,
  ChannelStats,
  Conversation,
  DncEntry,
  EndUser,
  Guardrail,
  GuardrailAction,
  GuardrailKind,
  Integration,
  Issue,
  IssueSeverity,
  IssueStats,
  IssueStatus,
  KnowledgeDocument,
  KnowledgeIndexState,
  KnowledgeIndexVersion,
  KnowledgeJob,
  KnowledgeSubmission,
  PhoneCall,
  PhoneNumber,
  Procedure,
  Sentiment,
  TelephonyCarrier,
  TelephonyStats,
  TestBatchResult,
  TestCheck,
  TestRun,
  TestStats,
  Tool,
  TranscriptItem,
  Version,
  Voice,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEventInfo,
  WebhookStats,
  WebhookTestResult,
  WorkflowCondition,
  WorkflowEdge,
  WorkflowNode,
  WorkflowNodeKind,
  WorkflowValidationIssue,
  WorkspaceAnalytics,
} from "./types";
import type { CampaignCsvConsent, CampaignCsvMapping, CampaignCsvPreview } from "./campaign-csv-preview";

export const API_BASE = (
  typeof window === "undefined"
    ? process.env.ONEONE_API_URL ?? "http://localhost:8000/api/v1"
    : "/api/v1"
).replace(/\/$/, "");

const REQUEST_TIMEOUT_MS = 15_000;

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number, readonly code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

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
    return await apiContextProvider();
  }
  return { baseUrl: API_BASE, headers: {}, credentials: "include" };
}

async function parseError(response: Response): Promise<{ message: string; code?: string }> {
  try {
    const payload = (await response.json()) as { detail?: unknown };
    if (typeof payload.detail === "string" && payload.detail.trim()) {
      return { message: payload.detail };
    }
    if (
      payload.detail &&
      typeof payload.detail === "object" &&
      "message" in payload.detail &&
      typeof (payload.detail as { message?: unknown }).message === "string"
    ) {
      const { message, code } = payload.detail as { message: string; code?: unknown };
      return { message, code: typeof code === "string" ? code : undefined };
    }
  } catch {
    // Non-JSON error body.
  }
  return { message: `Request failed (${response.status})` };
}

export async function request<T>(
  path: string,
  options: {
    method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
    body?: unknown;
    formData?: FormData;
    headers?: Record<string, string>;
    timeoutMs?: number;
    signal?: AbortSignal;
  } = {}
): Promise<T> {
  const controller = new AbortController();
  const stop = () => controller.abort();
  if (options.signal?.aborted) stop();
  else options.signal?.addEventListener("abort", stop, { once: true });
  const timeout = setTimeout(
    () => controller.abort(),
    options.timeoutMs ?? REQUEST_TIMEOUT_MS
  );
  try {
    const context = await resolveApiContext();
    let response: Response;
    try {
      response = await fetch(`${context.baseUrl}${path}`, {
        method: options.method ?? "GET",
        cache: "no-store",
        headers:
          options.formData === undefined && options.body !== undefined
            ? {
                ...context.headers,
                ...options.headers,
                "Content-Type": "application/json",
              }
            : { ...context.headers, ...options.headers },
        credentials: context.credentials,
        body:
          options.formData ??
          (options.body !== undefined ? JSON.stringify(options.body) : undefined),
        signal: controller.signal,
      });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") {
        throw new ApiError("The OneOne API request timed out", 0);
      }
      throw new ApiError(
        `Cannot reach the OneOne API at ${context.baseUrl}`,
        0
      );
    }
    if (!response.ok) {
      const { message, code } = await parseError(response);
      throw new ApiError(message, response.status, code);
    }
    if (response.status === 204) return {} as T;
    return (await response.json()) as T;
  } finally {
    clearTimeout(timeout);
    options.signal?.removeEventListener("abort", stop);
  }
}

function apiGet<T>(path: string, timeoutMs = REQUEST_TIMEOUT_MS): Promise<T> {
  return request<T>(path, { timeoutMs });
}

function apiSend<T>(
  path: string,
  method: "POST" | "PATCH" | "PUT" | "DELETE",
  body?: unknown,
  timeoutMs = REQUEST_TIMEOUT_MS,
  headers?: Record<string, string>
): Promise<T> {
  return request<T>(path, { method, body, timeoutMs, headers });
}

function apiUpload<T>(
  path: string,
  formData: FormData,
  timeoutMs = 60_000
): Promise<T> {
  return request<T>(path, { method: "POST", formData, timeoutMs });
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
  temperature: number;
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
  guardrail_action: "block" | "warn" | "redact" | null;
  latency_ms: number | null;
}

interface ApiConversationSummary {
  id: string;
  agent_id: string;
  agent_name: string;
  user_name: string;
  channel: string;
  outcome: string;
  duration_sec: number;
  cost: number;
  started_at: string;
  summary: string;
}

interface ApiConversationInboxItem extends ApiConversationSummary {
  user_email: string;
  sentiment: string;
  llm_cost: number;
  tags: string[];
  score: number;
  evaluation: {
    task_completion: number;
    tone: number;
    accuracy: number;
  };
}

interface ApiConversation extends ApiConversationInboxItem {
  transcript: ApiTranscriptItem[];
}

interface ApiList<T> {
  items: T[];
  total?: number;
}

interface ApiKnowledgeJob {
  id: string;
  document_id: string;
  operation: string;
  status: string;
  document_revision: number;
  attempts: number;
  max_attempts: number;
  error: string;
  retryable: boolean;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  available_at: string;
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
  latest_job?: ApiKnowledgeJob | null;
  updated_at: string;
}

interface ApiKnowledgeSubmission {
  document: ApiKnowledgeDocument;
  job: ApiKnowledgeJob | null;
}

interface ApiKnowledgeIndexVersion {
  id: string;
  status: string;
  active: boolean;
  provider: string;
  model: string;
  model_revision: string;
  dimensions: number;
  document_count: number;
  chunk_count: number;
  token_count: number;
  failure_reason: string;
  created_at: string;
  ready_at: string | null;
}

interface ApiKnowledgeIndexList {
  active_version_id: string | null;
  active_version_stale: boolean;
  building_job_id: string | null;
  rebuild_requested: boolean;
  versions: ApiKnowledgeIndexVersion[];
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

interface ApiRecordingPolicy {
  enabled: boolean;
  mode: string;
  status: string;
  blocked_reason: string;
  disclosure_text: string;
  disclosure_required: boolean;
  consent_required: boolean;
  consent_methods: string[];
  disclosure_played_at: string | null;
  consent_granted_at: string | null;
  consent_withdrawn_at: string | null;
  capture_started_at: string | null;
}

interface ApiRecordingConsentEvent {
  event_type: string;
  method: string;
  actor_type: string;
  occurred_at: string;
  note: string;
}

interface ApiCallRecording {
  id: string;
  status: string;
  channels: string;
  format: string;
  duration_sec: number;
  size_bytes: number;
  requested_at: string;
  available_at: string | null;
  expires_at: string | null;
  deleted_at: string | null;
  failure_reason: string;
  deletion_status: string;
  can_play: boolean;
  can_download: boolean;
  can_export: boolean;
  can_delete: boolean;
}

interface ApiCallRecordingState {
  call_id: string;
  policy: ApiRecordingPolicy;
  recording: ApiCallRecording | null;
  consent_events: ApiRecordingConsentEvent[];
  legacy_recording_url: string;
}

interface ApiCallRecordingStart {
  status: string;
  recording: ApiCallRecording | null;
}

interface ApiCallRecordingDelete {
  status: string;
  recording_id: string;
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
  release_id: string | null;
  configuration_digest: string;
  target: string;
  tool_mode: string;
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
  consent_source: string;
  consent_confirmed_at: string | null;
  consent_confirmed_by: string;
  consent_withdrawn_at: string | null;
  pause_reason: string;
  paused_at: string | null;
  dnc_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ApiCampaignStats {
  workspace_timezone?: string;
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

interface ApiCampaignContact {
  id: number;
  campaign_id: string;
  phone: string;
  name: string;
  status: string;
  attempts: number;
  last_attempt_at: string | null;
  last_call_id: string | null;
  last_outcome: string;
  next_attempt_at: string | null;
  consent_confirmed: boolean | null;
  consent_source: string;
  consent_confirmed_at: string | null;
  consent_confirmed_by: string;
  consent_note: string;
  consent_withdrawn_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ApiCampaignContactImportResult {
  imported: number;
  skipped: number;
  invalid: number;
  dnc: number;
  total: number;
}

interface ApiCampaignDispatchAccepted {
  run_id: string;
  campaign_id: string;
  action: string;
  status: string;
  enqueued: number;
  skipped: number;
  job_ids: string[];
  skip_reasons: Record<string, number>;
  contact_id: number | null;
  duplicate: boolean;
  replayed: boolean;
  campaign: ApiCampaign;
}

interface ApiCampaignDispatchProgress {
  queued: number;
  claimed: number;
  dialing: number;
  accepted: number;
  ambiguous: number;
  blocked: number;
  terminal: number;
  cancelled: number;
  attempts: Record<string, number>;
  next_eligible_at: string | null;
  last_error: string;
  pause_reason: string;
}

interface ApiCampaignDispatchJob {
  id: string;
  contact_id: number | null;
  kind: string;
  status: string;
  attempt_count: number;
  eligible_at: string;
  dispatched_at: string | null;
  pause_reason: string;
  last_error: string;
  updated_at: string;
}

interface ApiCampaignAttempt {
  id: number;
  campaign_id: string;
  contact_id: number;
  phone: string;
  name: string;
  attempt_number: number;
  status: string;
  outcome: string;
  error: string;
  provider_call_id: string;
  call_id: string | null;
  call_status: string | null;
  carrier_request_state: string | null;
  dialed_at: string | null;
  accepted_at: string | null;
  ended_at: string | null;
  reconciled_at: string | null;
  reconciled_by: string;
}

interface ApiCampaignDispatchStatus {
  campaign_id: string;
  progress: ApiCampaignDispatchProgress;
  jobs: ApiCampaignDispatchJob[];
  attempts: ApiCampaignAttempt[];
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
  available: boolean;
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
  id: number | string;
  endpoint_id: string;
  event: string;
  status: WebhookDelivery["status"];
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

interface ApiGuardrail {
  id: string;
  agent_id: string;
  name: string;
  kind: string;
  action: string;
  config: Record<string, unknown>;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

interface ApiProcedure {
  id: string;
  agent_id: string;
  name: string;
  description: string;
  trigger: string;
  steps: string[];
  position: number;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

interface ApiVersion {
  id: string;
  agent_id: string;
  version: number;
  label: string;
  snapshot: Record<string, unknown>;
  created_by: string;
  created_at: string;
}

interface ApiWorkflowValidationIssue {
  severity: "error" | "warning";
  code: string;
  message: string;
  node_id: string | null;
  edge_id: string | null;
}

interface ApiWorkflow {
  id: string;
  agent_id: string;
  schema_version: number;
  revision: number;
  nodes: Array<Record<string, unknown>>;
  edges: Array<Record<string, unknown>>;
  validation_issues: ApiWorkflowValidationIssue[];
  updated_by: string;
  updated_at: string;
}

interface ApiEndUser {
  id: string;
  name: string;
  email: string;
  phone: string;
  tags: string[];
  metadata: Record<string, unknown>;
  first_seen_at: string;
  last_seen_at: string;
  created_at: string;
}

interface ApiIssue {
  id: string;
  title: string;
  description: string;
  agent_id: string | null;
  conversation_id: string | null;
  severity: string;
  status: string;
  assignee: string;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ApiIssueStats {
  total: number;
  open: number;
  investigating: number;
  resolved: number;
  ignored: number;
  critical: number;
  high: number;
}

interface ApiIntegration {
  id: string;
  provider: string;
  name: string;
  status: string;
  config: Record<string, unknown>;
  has_credentials: boolean;
  readiness?: { ready: boolean; reason: string | null };
  last_synced_at: string | null;
  created_at: string;
  updated_at: string;
}

interface ApiVoice {
  id: string;
  name: string;
  provider: string;
  language: string;
  gender: string;
  description: string;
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
const GUARDRAIL_KINDS: GuardrailKind[] = ["blocklist", "topic", "pii", "length", "custom"];
const GUARDRAIL_ACTIONS: GuardrailAction[] = ["block", "warn", "redact"];
const ISSUE_SEVERITIES: IssueSeverity[] = ["low", "medium", "high", "critical"];
const ISSUE_STATUSES: IssueStatus[] = ["open", "investigating", "resolved", "ignored"];
const WORKFLOW_NODE_KINDS: WorkflowNodeKind[] = [
  "trigger",
  "agent",
  "tool",
  "logic",
  "transfer",
  "end",
];

function oneOf<T extends string>(values: readonly T[], value: string, fallback: T): T {
  return values.includes(value as T) ? (value as T) : fallback;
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

function mapKnowledgeJob(job: ApiKnowledgeJob): KnowledgeJob {
  return {
    id: job.id,
    documentId: job.document_id,
    operation: oneOf(["create", "update", "reindex"] as const, job.operation, "reindex"),
    status: oneOf(
      ["queued", "running", "completed", "failed"] as const,
      job.status,
      "queued"
    ),
    documentRevision: job.document_revision,
    attempts: job.attempts,
    maxAttempts: job.max_attempts,
    error: job.error,
    retryable: job.retryable,
    createdAt: job.created_at,
    updatedAt: job.updated_at,
    startedAt: job.started_at,
    finishedAt: job.finished_at,
    availableAt: job.available_at,
  };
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
    job: document.latest_job ? mapKnowledgeJob(document.latest_job) : null,
  };
}

function mapKnowledgeSubmission(submission: ApiKnowledgeSubmission): KnowledgeSubmission {
  return {
    document: mapKnowledgeDocument(submission.document),
    job: submission.job ? mapKnowledgeJob(submission.job) : null,
  };
}

function mapKnowledgeIndexVersion(version: ApiKnowledgeIndexVersion): KnowledgeIndexVersion {
  return {
    id: version.id,
    status: oneOf(
      ["building", "ready", "failed"] as const,
      version.status,
      "building"
    ),
    active: version.active,
    provider: version.provider,
    model: version.model,
    modelRevision: version.model_revision,
    dimensions: version.dimensions,
    documentCount: version.document_count,
    chunkCount: version.chunk_count,
    tokenCount: version.token_count,
    failureReason: version.failure_reason,
    createdAt: version.created_at,
    readyAt: version.ready_at,
  };
}

export type { KnowledgeIndexState, KnowledgeIndexVersion };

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

const RECORDING_POLICY_STATUSES = [
  "disabled",
  "blocked",
  "awaiting_disclosure",
  "awaiting_consent",
  "ready",
  "started",
  "withdrawn",
  "failed",
] as const;

function mapRecordingPolicy(policy: ApiRecordingPolicy): CallRecordingPolicyInfo {
  return {
    enabled: policy.enabled,
    mode: policy.mode,
    status: oneOf(RECORDING_POLICY_STATUSES, policy.status, "blocked"),
    blockedReason: policy.blocked_reason,
    disclosureText: policy.disclosure_text,
    disclosureRequired: policy.disclosure_required,
    consentRequired: policy.consent_required,
    consentMethods: policy.consent_methods,
    disclosurePlayedAt: policy.disclosure_played_at
      ? ensureUtc(policy.disclosure_played_at)
      : null,
    consentGrantedAt: policy.consent_granted_at
      ? ensureUtc(policy.consent_granted_at)
      : null,
    consentWithdrawnAt: policy.consent_withdrawn_at
      ? ensureUtc(policy.consent_withdrawn_at)
      : null,
    captureStartedAt: policy.capture_started_at
      ? ensureUtc(policy.capture_started_at)
      : null,
  };
}

function mapRecordingConsentEvent(
  event: ApiRecordingConsentEvent
): CallRecordingConsentEvent {
  return {
    eventType: event.event_type,
    method: event.method,
    actorType: event.actor_type,
    occurredAt: ensureUtc(event.occurred_at),
    note: event.note,
  };
}

function mapCallRecording(recording: ApiCallRecording): CallRecordingInfo {
  return {
    id: recording.id,
    status: recording.status,
    channels: recording.channels,
    format: recording.format,
    durationSec: recording.duration_sec,
    sizeBytes: recording.size_bytes,
    requestedAt: ensureUtc(recording.requested_at),
    availableAt: recording.available_at ? ensureUtc(recording.available_at) : null,
    expiresAt: recording.expires_at ? ensureUtc(recording.expires_at) : null,
    deletedAt: recording.deleted_at ? ensureUtc(recording.deleted_at) : null,
    failureReason: recording.failure_reason,
    deletionStatus: recording.deletion_status,
    canPlay: recording.can_play,
    canDownload: recording.can_download,
    canExport: recording.can_export,
    canDelete: recording.can_delete,
  };
}

function mapCallRecordingState(state: ApiCallRecordingState): CallRecordingState {
  return {
    callId: state.call_id,
    policy: mapRecordingPolicy(state.policy),
    recording: state.recording ? mapCallRecording(state.recording) : null,
    consentEvents: state.consent_events.map(mapRecordingConsentEvent),
    legacyRecordingUrl: state.legacy_recording_url,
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
    releaseId: run.release_id,
    configurationDigest: run.configuration_digest,
    target: run.target,
    toolMode: run.tool_mode,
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
    consentSource: campaign.consent_source ?? "",
    consentConfirmedAt: campaign.consent_confirmed_at
      ? ensureUtc(campaign.consent_confirmed_at)
      : null,
    consentConfirmedBy: campaign.consent_confirmed_by ?? "",
    consentWithdrawnAt: campaign.consent_withdrawn_at
      ? ensureUtc(campaign.consent_withdrawn_at)
      : null,
    pauseReason: campaign.pause_reason ?? "",
    pausedAt: campaign.paused_at ? ensureUtc(campaign.paused_at) : null,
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

const CAMPAIGN_CONTACT_STATUSES: CampaignContactStatus[] = [
  "pending",
  "dialed",
  "in_progress",
  "dialing",
  "ambiguous",
  "completed",
  "dnc",
  "failed",
];

function mapCampaignContact(contact: ApiCampaignContact): CampaignContact {
  return {
    id: contact.id,
    campaignId: contact.campaign_id,
    phone: contact.phone,
    name: contact.name,
    status: oneOf(CAMPAIGN_CONTACT_STATUSES, contact.status, "pending"),
    attempts: contact.attempts,
    lastAttemptAt: contact.last_attempt_at ? ensureUtc(contact.last_attempt_at) : null,
    lastCallId: contact.last_call_id,
    lastOutcome: contact.last_outcome ?? "",
    nextAttemptAt: contact.next_attempt_at ? ensureUtc(contact.next_attempt_at) : null,
    consentConfirmed: contact.consent_confirmed ?? null,
    consentSource: contact.consent_source ?? "",
    consentConfirmedAt: contact.consent_confirmed_at
      ? ensureUtc(contact.consent_confirmed_at)
      : null,
    consentConfirmedBy: contact.consent_confirmed_by ?? "",
    consentNote: contact.consent_note ?? "",
    consentWithdrawnAt: contact.consent_withdrawn_at
      ? ensureUtc(contact.consent_withdrawn_at)
      : null,
    createdAt: ensureUtc(contact.created_at),
    updatedAt: ensureUtc(contact.updated_at),
  };
}

function mapDispatchAccepted(
  result: ApiCampaignDispatchAccepted
): CampaignDispatchAccepted {
  return {
    runId: result.run_id,
    campaignId: result.campaign_id,
    action: result.action,
    status: result.status,
    enqueued: result.enqueued,
    skipped: result.skipped,
    jobIds: result.job_ids,
    skipReasons: result.skip_reasons ?? {},
    contactId: result.contact_id,
    duplicate: result.duplicate,
    replayed: result.replayed,
    campaign: mapCampaign(result.campaign),
  };
}

function mapDispatchProgress(
  progress: ApiCampaignDispatchProgress
): CampaignDispatchProgress {
  return {
    queued: progress.queued,
    claimed: progress.claimed,
    dialing: progress.dialing,
    accepted: progress.accepted,
    ambiguous: progress.ambiguous,
    blocked: progress.blocked,
    terminal: progress.terminal,
    cancelled: progress.cancelled,
    attempts: progress.attempts ?? {},
    nextEligibleAt: progress.next_eligible_at
      ? ensureUtc(progress.next_eligible_at)
      : null,
    lastError: progress.last_error ?? "",
    pauseReason: progress.pause_reason ?? "",
  };
}

function mapDispatchJob(job: ApiCampaignDispatchJob): CampaignDispatchJob {
  return {
    id: job.id,
    contactId: job.contact_id,
    kind: job.kind,
    status: oneOf(
      ["queued", "claimed", "dialing", "accepted", "ambiguous", "blocked", "terminal", "cancelled"] as const,
      job.status,
      "queued"
    ),
    attemptCount: job.attempt_count,
    eligibleAt: ensureUtc(job.eligible_at),
    dispatchedAt: job.dispatched_at ? ensureUtc(job.dispatched_at) : null,
    pauseReason: job.pause_reason ?? "",
    lastError: job.last_error ?? "",
    updatedAt: ensureUtc(job.updated_at),
  };
}

function mapCampaignAttempt(attempt: ApiCampaignAttempt): CampaignAttempt {
  return {
    id: attempt.id,
    campaignId: attempt.campaign_id,
    contactId: attempt.contact_id,
    phone: attempt.phone,
    name: attempt.name,
    attemptNumber: attempt.attempt_number,
    status: oneOf(
      ["claimed", "dialing", "accepted", "ambiguous", "terminal", "cancelled"] as const,
      attempt.status,
      "dialing"
    ),
    outcome: attempt.outcome,
    error: attempt.error,
    providerCallId: attempt.provider_call_id,
    callId: attempt.call_id,
    callStatus: attempt.call_status,
    carrierRequestState: attempt.carrier_request_state,
    dialedAt: attempt.dialed_at ? ensureUtc(attempt.dialed_at) : null,
    acceptedAt: attempt.accepted_at ? ensureUtc(attempt.accepted_at) : null,
    endedAt: attempt.ended_at ? ensureUtc(attempt.ended_at) : null,
    reconciledAt: attempt.reconciled_at ? ensureUtc(attempt.reconciled_at) : null,
    reconciledBy: attempt.reconciled_by,
  };
}

function mapCampaignContactImport(
  result: ApiCampaignContactImportResult
): CampaignContactImportResult {
  return {
    imported: result.imported,
    skipped: result.skipped,
    invalid: result.invalid,
    dnc: result.dnc,
    total: result.total,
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
      available: analytics.latency.available,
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
    status: delivery.status,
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
    temperature: agent.temperature,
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
    ...(item.guardrail_action ? { guardrailAction: item.guardrail_action } : {}),
    ...(item.latency_ms != null ? { latencyMs: item.latency_ms } : {}),
  };
}

function mapConversationSummary(conversation: ApiConversationSummary) {
  return {
    id: conversation.id,
    agentId: conversation.agent_id,
    agentName: conversation.agent_name,
    userName: conversation.user_name,
    channel: oneOf(CHANNELS, conversation.channel, "Web"),
    outcome: conversation.outcome,
    durationSec: conversation.duration_sec,
    cost: conversation.cost,
    ...conversationStartedAt(conversation.started_at),
    summary: conversation.summary,
  };
}

function mapConversationInboxItem(conversation: ApiConversationInboxItem): ConversationInboxItem {
  return {
    ...mapConversationSummary(conversation),
    userEmail: conversation.user_email,
    sentiment: oneOf(SENTIMENTS, conversation.sentiment, "neutral"),
    llmCost: conversation.llm_cost,
    tags: conversation.tags,
    score: conversation.score,
    evaluation: {
      taskCompletion: conversation.evaluation.task_completion,
      tone: conversation.evaluation.tone,
      accuracy: conversation.evaluation.accuracy,
    },
  };
}

function mapConversation(conversation: ApiConversation): Conversation {
  return {
    ...mapConversationInboxItem(conversation),
    transcript: conversation.transcript.map(mapTranscriptItem),
  };
}

function mapGuardrail(guardrail: ApiGuardrail): Guardrail {
  return {
    id: guardrail.id,
    agentId: guardrail.agent_id,
    name: guardrail.name,
    kind: oneOf(GUARDRAIL_KINDS, guardrail.kind, "custom"),
    action: oneOf(GUARDRAIL_ACTIONS, guardrail.action, "block"),
    config: guardrail.config,
    enabled: guardrail.enabled,
    createdAt: ensureUtc(guardrail.created_at),
    updatedAt: ensureUtc(guardrail.updated_at),
  };
}

function mapProcedure(procedure: ApiProcedure): Procedure {
  return {
    id: procedure.id,
    agentId: procedure.agent_id,
    name: procedure.name,
    description: procedure.description,
    trigger: procedure.trigger,
    steps: procedure.steps,
    position: procedure.position,
    enabled: procedure.enabled,
    createdAt: ensureUtc(procedure.created_at),
    updatedAt: ensureUtc(procedure.updated_at),
  };
}

function mapVersion(version: ApiVersion): Version {
  return {
    id: version.id,
    agentId: version.agent_id,
    version: version.version,
    label: version.label || `v${version.version}`,
    snapshot: version.snapshot,
    createdBy: version.created_by,
    createdAt: ensureUtc(version.created_at),
  };
}

function mapWorkflowNode(raw: Record<string, unknown>): WorkflowNode {
  const config =
    raw.config && typeof raw.config === "object" && !Array.isArray(raw.config)
      ? { ...(raw.config as Record<string, unknown>) }
      : {};
  return {
    id: typeof raw.id === "string" ? raw.id : `node_${Math.random().toString(36).slice(2, 10)}`,
    kind: oneOf(WORKFLOW_NODE_KINDS, String(raw.kind ?? "agent"), "agent"),
    title: typeof raw.title === "string" ? raw.title : "Untitled node",
    subtitle: typeof raw.subtitle === "string" ? raw.subtitle : "",
    x: typeof raw.x === "number" ? raw.x : 0,
    y: typeof raw.y === "number" ? raw.y : 0,
    config,
  };
}

function mapWorkflowCondition(raw: unknown): WorkflowCondition | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const value = raw as Record<string, unknown>;
  if (value.type === "always") return { type: "always" };
  if (value.type === "caller_text" && typeof value.value === "string") {
    return {
      type: "caller_text",
      operator: oneOf(
        ["contains", "equals", "starts_with", "ends_with"] as const,
        String(value.operator ?? "contains"),
        "contains"
      ),
      value: value.value,
      case_sensitive: value.case_sensitive === true,
    };
  }
  if (value.type === "tool_result" && typeof value.tool === "string") {
    return {
      type: "tool_result",
      tool: value.tool,
      status:
        value.status === "success" || value.status === "error" ? value.status : null,
      field: typeof value.field === "string" ? value.field : null,
      operator: oneOf(
        [
          "equals",
          "not_equals",
          "contains",
          "greater_than",
          "greater_or_equal",
          "less_than",
          "less_or_equal",
          "exists",
        ] as const,
        String(value.operator ?? "equals"),
        "equals"
      ),
      value:
        typeof value.value === "string" ||
        typeof value.value === "number" ||
        typeof value.value === "boolean"
          ? value.value
          : null,
    };
  }
  return null;
}

function mapWorkflowValidationIssue(raw: ApiWorkflowValidationIssue): WorkflowValidationIssue {
  return {
    severity: raw.severity,
    code: raw.code,
    message: raw.message,
    nodeId: raw.node_id,
    edgeId: raw.edge_id,
  };
}

function mapWorkflowEdge(raw: Record<string, unknown>): WorkflowEdge {
  return {
    id: typeof raw.id === "string" ? raw.id : `edge_${Math.random().toString(36).slice(2, 10)}`,
    from: typeof raw.from === "string" ? raw.from : "",
    to: typeof raw.to === "string" ? raw.to : "",
    ...(typeof raw.label === "string" && raw.label ? { label: raw.label } : {}),
    priority: typeof raw.priority === "number" ? raw.priority : 0,
    condition: mapWorkflowCondition(raw.condition),
  };
}

function mapEndUser(user: ApiEndUser): EndUser {
  return {
    id: user.id,
    name: user.name,
    email: user.email,
    phone: user.phone,
    tags: user.tags,
    metadata: user.metadata,
    firstSeenAt: ensureUtc(user.first_seen_at),
    lastSeenAt: ensureUtc(user.last_seen_at),
    createdAt: ensureUtc(user.created_at),
  };
}

function mapIssue(issue: ApiIssue): Issue {
  return {
    id: issue.id,
    title: issue.title,
    description: issue.description,
    agentId: issue.agent_id,
    conversationId: issue.conversation_id,
    severity: oneOf(ISSUE_SEVERITIES, issue.severity, "medium"),
    status: oneOf(ISSUE_STATUSES, issue.status, "open"),
    assignee: issue.assignee,
    resolvedAt: issue.resolved_at ? ensureUtc(issue.resolved_at) : null,
    createdAt: ensureUtc(issue.created_at),
    updatedAt: ensureUtc(issue.updated_at),
  };
}

function mapIssueStats(stats: ApiIssueStats): IssueStats {
  return {
    total: stats.total,
    open: stats.open,
    investigating: stats.investigating,
    resolved: stats.resolved,
    ignored: stats.ignored,
    critical: stats.critical,
    high: stats.high,
  };
}

function mapIntegration(integration: ApiIntegration): Integration {
  return {
    id: integration.id,
    provider: integration.provider,
    name: integration.name,
    status: oneOf(
      ["connected", "disconnected", "error"] as const,
      integration.status,
      "disconnected"
    ),
    config: integration.config,
    hasCredentials: integration.has_credentials,
    readiness: integration.readiness ?? null,
    lastSyncedAt: integration.last_synced_at
      ? ensureUtc(integration.last_synced_at)
      : null,
    createdAt: ensureUtc(integration.created_at),
    updatedAt: ensureUtc(integration.updated_at),
  };
}

function mapVoice(voice: ApiVoice): Voice {
  return {
    id: voice.id,
    name: voice.name,
    provider: voice.provider,
    language: voice.language,
    gender: voice.gender,
    description: voice.description,
  };
}

export async function listAgents(): Promise<Agent[]> {
  const data = await apiGet<ApiList<ApiAgent>>("/agents?limit=100");
  return data.items.map(mapAgent);
}

export async function listAgentDirectory(limit = 100): Promise<AgentDirectoryEntry[]> {
  const entries = await apiGet<Pick<ApiAgent, "id" | "name" | "initials" | "color" | "status">[]>(
    `/agents/directory/entries?limit=${limit}`,
  );
  return entries.map((entry) => ({
    ...entry,
    color: oneOf(AGENT_COLORS, entry.color, "stone"),
    status: oneOf(AGENT_STATUSES, entry.status, "draft"),
  }));
}

const AGENT_TEMPLATES: Record<
  string,
  { color: string; tags: string[]; first_message: string; system_prompt: string }
> = {
  support: {
    color: "emerald",
    tags: ["support", "inbound"],
    first_message: "Hi, you've reached support. What can I help you with today?",
    system_prompt:
      "You are a support agent. Identify the customer's issue, search the knowledge base, attempt first-line resolution, and escalate with a concise summary when needed.",
  },
  booking: {
    color: "amber",
    tags: ["booking", "inbound"],
    first_message: "Hi! I can help with availability, bookings, and changes. What do you need?",
    system_prompt:
      "You are a booking agent. Help callers check availability and make, change, or cancel reservations. Confirm every booking clearly.",
  },
  sales: {
    color: "violet",
    tags: ["sales", "outbound"],
    first_message: "Hi, I'm calling about your recent request. Do you have two minutes to chat?",
    system_prompt:
      "You are an outbound sales agent. Qualify each lead against BANT, stay concise, and book a demo when the lead is a fit.",
  },
  reminders: {
    color: "blue",
    tags: ["reminders", "outbound"],
    first_message: "Hi, this is a quick reminder about your upcoming appointment.",
    system_prompt:
      "You are an appointment reminder agent. Confirm the appointment, offer to reschedule, and avoid discussing confidential details.",
  },
};

export interface NewAgent {
  name: string;
  description?: string;
  voiceId: string;
  template?: string;
}

export async function createAgent(input: NewAgent): Promise<Agent> {
  const template = AGENT_TEMPLATES[input.template ?? "blank"] ?? {
    color: "stone",
    tags: [],
    first_message: "",
    system_prompt: "",
  };
  const data = await apiSend<ApiAgent>("/agents", "POST", {
    name: input.name,
    description: input.description ?? "",
    voice_id: input.voiceId,
    ...template,
  });
  return mapAgent(data);
}

export type ConversationSearchParams = Record<string, string | string[] | undefined>;

export interface ConversationListFilters {
  page: number;
  includePreviews: boolean;
  q: string;
  channel: Channel | "all";
  outcome: string;
  sortOrder: "newest" | "oldest";
}

export type ConversationInboxItem = Omit<Conversation, "transcript">;

export interface ConversationPage<Item = Conversation> {
  items: Item[];
  total: number;
  limit: number;
  offset: number;
}

const conversationChannels = ["Web", "Phone", "WhatsApp", "SMS", "Slack"] as const;

export function parseConversationListFilters(params: ConversationSearchParams): ConversationListFilters {
  function value(key: string) {
    const raw = params[key];
    return typeof raw === "string" ? raw : "";
  }
  const channel = value("channel");
  const page = Number(value("page"));
  return {
    page: Number.isSafeInteger(page) && page > 0 && page <= Number.MAX_SAFE_INTEGER / 100
      ? page
      : 1,
    includePreviews: value("previews") === "1",
    q: value("q").trim().slice(0, 120),
    channel: conversationChannels.find((item) => item === channel) ?? "all",
    outcome: value("outcome").slice(0, 40) || "all",
    sortOrder: value("sort") === "oldest" ? "oldest" : "newest",
  };
}

function conversationListQuery(
  filters: ConversationListFilters,
  agentId: string | undefined,
  limit: number,
): URLSearchParams {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String((filters.page - 1) * limit),
    include_previews: String(filters.includePreviews),
    sort_order: filters.sortOrder,
  });
  if (agentId) query.set("agent_id", agentId);
  if (filters.q) query.set("q", filters.q);
  if (filters.channel !== "all") query.set("channel", filters.channel);
  if (filters.outcome !== "all") query.set("outcome", filters.outcome);
  return query;
}

export async function listConversationsPage(
  filters: ConversationListFilters,
  agentId?: string,
  limit = 50,
): Promise<ConversationPage> {
  const query = conversationListQuery(filters, agentId, limit);
  const data = await apiGet<ConversationPage<ApiConversation>>(`/conversations?${query}`);
  return { ...data, items: data.items.map(mapConversation) };
}

export async function listConversationInboxPage(
  filters: ConversationListFilters,
  agentId?: string,
  limit = 50,
): Promise<ConversationPage<ConversationInboxItem>> {
  const query = conversationListQuery(filters, agentId, limit);
  const data = await apiGet<ConversationPage<ApiConversationInboxItem>>(
    `/conversations/inbox/summaries?${query}`,
  );
  return { ...data, items: data.items.map(mapConversationInboxItem) };
}

export async function listConversations(agentId?: string): Promise<Conversation[]> {
  // The dashboard still takes a bounded sample, now filtered on the server.
  return (await listConversationsPage(parseConversationListFilters({}), agentId, 100)).items;
}

export async function getConversationTranscript(
  conversationId: string,
  signal?: AbortSignal,
): Promise<TranscriptItem[]> {
  const conversation = await request<ApiConversation>(
    `/conversations/${encodeURIComponent(conversationId)}`,
    { signal },
  );
  if (conversation.id !== conversationId) {
    throw new ApiError("The requested conversation could not be verified", 502);
  }
  return conversation.transcript.map(mapTranscriptItem);
}

export async function listRecentConversations(limit: number, agentId?: string) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (agentId) query.set("agent_id", agentId);
  const items = await apiGet<ApiConversationSummary[]>(`/conversations/recent/summaries?${query}`);
  return items.map(mapConversationSummary);
}

export async function getAgentFromApi(agentId: string): Promise<Agent | null> {
  try {
    const data = await apiGet<ApiAgent>(`/agents/${encodeURIComponent(agentId)}`);
    return mapAgent(data);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export interface AgentPatch {
  name?: string;
  description?: string;
  status?: AgentStatus;
  voiceId?: string;
  llmProvider?: string;
  llmModel?: string;
  language?: string;
  temperature?: number;
  tags?: string[];
  firstMessage?: string;
  systemPrompt?: string;
}

export async function updateAgent(agentId: string, patch: AgentPatch): Promise<Agent> {
  const body: Record<string, unknown> = {};
  if (patch.name !== undefined) body.name = patch.name;
  if (patch.description !== undefined) body.description = patch.description;
  if (patch.status !== undefined) body.status = patch.status;
  if (patch.voiceId !== undefined) body.voice_id = patch.voiceId;
  if (patch.llmProvider !== undefined) body.llm_provider = patch.llmProvider;
  if (patch.llmModel !== undefined) body.llm_model = patch.llmModel;
  if (patch.language !== undefined) body.language = patch.language;
  if (patch.temperature !== undefined) body.temperature = patch.temperature;
  if (patch.tags !== undefined) body.tags = patch.tags;
  if (patch.firstMessage !== undefined) body.first_message = patch.firstMessage;
  if (patch.systemPrompt !== undefined) body.system_prompt = patch.systemPrompt;
  const data = await apiSend<ApiAgent>(
    `/agents/${encodeURIComponent(agentId)}`,
    "PATCH",
    body
  );
  return mapAgent(data);
}

export async function deleteAgent(agentId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/agents/${encodeURIComponent(agentId)}`,
    "DELETE"
  );
}

export async function duplicateAgent(agentId: string, name?: string): Promise<Agent> {
  const data = await apiSend<ApiAgent>(
    `/agents/${encodeURIComponent(agentId)}/duplicate`,
    "POST",
    name ? { name } : {}
  );
  return mapAgent(data);
}

export async function listKnowledgeDocuments(agentId?: string): Promise<KnowledgeDocument[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiKnowledgeDocument>>(
    `/knowledge/documents?${query}`
  );
  return data.items.map(mapKnowledgeDocument);
}

export interface NewKnowledgeDocument {
  name: string;
  type: KnowledgeDocument["type"];
  content: string;
  agentIds?: string[];
}

export async function createKnowledgeDocument(
  input: NewKnowledgeDocument
): Promise<KnowledgeSubmission> {
  const data = await apiSend<ApiKnowledgeSubmission>("/knowledge/documents", "POST", {
    name: input.name,
    type: input.type,
    content: input.content,
    agent_ids: input.agentIds ?? [],
  });
  return mapKnowledgeSubmission(data);
}

export async function uploadKnowledgeDocument(
  file: File,
  input: { name?: string; agentIds?: string[] } = {}
): Promise<KnowledgeSubmission> {
  const form = new FormData();
  form.append("file", file);
  if (input.name?.trim()) form.append("name", input.name.trim());
  if (input.agentIds?.length) form.append("agent_ids", input.agentIds.join(","));
  const data = await apiUpload<ApiKnowledgeSubmission>(
    "/knowledge/documents/upload",
    form
  );
  return mapKnowledgeSubmission(data);
}

export async function deleteKnowledgeDocument(documentId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/knowledge/documents/${encodeURIComponent(documentId)}`,
    "DELETE"
  );
}

export async function reindexKnowledgeDocument(
  documentId: string
): Promise<KnowledgeSubmission> {
  const data = await apiSend<ApiKnowledgeSubmission>(
    `/knowledge/documents/${encodeURIComponent(documentId)}/reindex`,
    "POST"
  );
  return mapKnowledgeSubmission(data);
}

export async function listKnowledgeJobs(
  filters: { documentId?: string; status?: KnowledgeJob["status"] } = {}
): Promise<KnowledgeJob[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (filters.documentId) query.set("document_id", filters.documentId);
  if (filters.status) query.set("status", filters.status);
  const data = await apiGet<ApiList<ApiKnowledgeJob>>(`/knowledge/jobs?${query}`);
  return data.items.map(mapKnowledgeJob);
}

export async function getKnowledgeJob(jobId: string): Promise<KnowledgeJob> {
  const data = await apiGet<ApiKnowledgeJob>(
    `/knowledge/jobs/${encodeURIComponent(jobId)}`
  );
  return mapKnowledgeJob(data);
}

export async function listKnowledgeIndexes(): Promise<KnowledgeIndexState> {
  const data = await apiGet<ApiKnowledgeIndexList>("/knowledge/indexes");
  return {
    activeVersionId: data.active_version_id,
    activeVersionStale: data.active_version_stale,
    buildingJobId: data.building_job_id,
    rebuildRequested: data.rebuild_requested,
    versions: data.versions.map(mapKnowledgeIndexVersion),
  };
}

export async function retryKnowledgeJob(jobId: string): Promise<KnowledgeSubmission> {
  const data = await apiSend<ApiKnowledgeSubmission>(
    `/knowledge/jobs/${encodeURIComponent(jobId)}/retry`,
    "POST"
  );
  return mapKnowledgeSubmission(data);
}

export interface KnowledgeSearchHit {
  chunkId: number;
  documentId: string;
  documentName: string;
  ordinal: number;
  text: string;
  score: number;
}

export async function searchKnowledge(
  query: string,
  agentId?: string,
  topK = 5
): Promise<KnowledgeSearchHit[]> {
  const data = await apiSend<{
    query: string;
    results: Array<{
      chunk_id: number;
      document_id: string;
      document_name: string;
      ordinal: number;
      text: string;
      score: number;
    }>;
    took_ms: number;
  }>("/knowledge/search", "POST", {
    query,
    agent_id: agentId ?? null,
    top_k: topK,
  });
  return data.results.map((hit) => ({
    chunkId: hit.chunk_id,
    documentId: hit.document_id,
    documentName: hit.document_name,
    ordinal: hit.ordinal,
    text: hit.text,
    score: hit.score,
  }));
}

export async function listTools(agentId?: string): Promise<Tool[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiTool>>(`/tools?${query}`);
  return data.items.map(mapTool);
}

export interface NewTool {
  name: string;
  description: string;
  method: Tool["method"];
  endpoint: string;
  parameters: Record<string, unknown>;
  agentIds?: string[];
}

export async function createTool(input: NewTool): Promise<Tool> {
  const data = await apiSend<ApiTool>("/tools", "POST", {
    name: input.name,
    kind: "webhook",
    method: input.method,
    endpoint: input.endpoint,
    description: input.description,
    parameters: input.parameters,
    agent_ids: input.agentIds ?? [],
  });
  return mapTool(data);
}

export async function deleteTool(toolId: string): Promise<void> {
  await apiSend<Record<string, never>>(`/tools/${encodeURIComponent(toolId)}`, "DELETE");
}

export interface ToolTestResult {
  status: "success" | "error";
  statusCode: number | null;
  latencyMs: number;
  responseBody: string;
}

export async function testTool(
  toolId: string,
  args: Record<string, unknown>,
  agentId?: string
): Promise<ToolTestResult> {
  const data = await apiSend<{
    status: string;
    status_code: number | null;
    latency_ms: number;
    response_body: string;
  }>(`/tools/${encodeURIComponent(toolId)}/test`, "POST", {
    arguments: args,
    agent_id: agentId ?? null,
  });
  return {
    status: data.status === "success" ? "success" : "error",
    statusCode: data.status_code,
    latencyMs: data.latency_ms,
    responseBody: data.response_body,
  };
}

export async function listTests(agentId?: string): Promise<AgentTest[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiTest>>(`/tests?${query}`);
  return data.items.map(mapTest);
}

export async function getTestStats(agentId?: string): Promise<TestStats> {
  const query = new URLSearchParams();
  if (agentId) query.set("agent_id", agentId);
  const suffix = query.toString() ? `?${query}` : "";
  const data = await apiGet<ApiTestStats>(`/tests/stats${suffix}`);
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
  toolFixtures?: Record<string, Record<string, unknown>>;
  turnExpectations?: Record<string, unknown>[];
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

export async function createAgentTest(input: NewAgentTest): Promise<AgentTest> {
  const data = await apiSend<ApiTest>("/tests", "POST", {
    ...(input.id ? { id: input.id } : {}),
    agent_id: input.agentId,
    name: input.name,
    description: input.description ?? "",
    type: input.type.toLowerCase(),
    scenario: input.scenario,
    tool_fixtures: input.toolFixtures ?? {},
    turn_expectations: input.turnExpectations ?? [],
    success_criteria: input.successCriteria ?? [],
    forbidden_phrases: input.forbiddenPhrases ?? [],
    expected_tools: input.expectedTools ?? [],
    enabled: input.enabled ?? true,
  });
  return mapTest(data);
}

export async function runAgentTest(testId: string, target: "draft" | "published" = "draft"): Promise<TestRun> {
  const data = await apiSend<ApiTestRun>(
    `/tests/${encodeURIComponent(testId)}/run`,
    "POST",
    { target },
    150_000
  );
  return mapTestRun(data);
}

export interface RunTestBatchInput {
  target?: "draft" | "published";
  agentId?: string;
  type?: AgentTest["type"];
  onlyFailing?: boolean;
}

export async function runAgentTestBatch(
  input: RunTestBatchInput = {}
): Promise<TestBatchResult> {
  const data = await apiSend<{
    runs: ApiTestRun[];
    total: number;
    passed: number;
    failed: number;
    took_ms: number;
    skipped: number;
  }>(
    "/tests/run",
    "POST",
    {
      agent_id: input.agentId ?? null,
      target: input.target ?? "draft",
      type: input.type ? input.type.toLowerCase() : null,
      only_failing: input.onlyFailing ?? true,
    },
    150_000
  );
  return {
    runs: data.runs.map(mapTestRun),
    total: data.total,
    passed: data.passed,
    failed: data.failed,
    tookMs: data.took_ms,
    skipped: data.skipped,
  };
}

export async function listTestRuns(testId: string, limit = 1): Promise<TestRun[]> {
  const query = new URLSearchParams({ test_id: testId, limit: String(limit) });
  const data = await apiGet<ApiList<ApiTestRun>>(`/tests/runs?${query}`);
  return data.items.map(mapTestRun);
}

export async function listPhoneNumbers(agentId?: string): Promise<PhoneNumber[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiPhoneNumber>>(`/telephony/numbers?${query}`);
  return data.items.map(mapPhoneNumber);
}

export async function listPhoneCalls(
  limit = 8,
  agentId?: string
): Promise<PhoneCall[]> {
  const query = new URLSearchParams({ limit: String(limit) });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiCall>>(`/telephony/calls?${query}`);
  return data.items.map(mapCall);
}

export type RecordingConsentAction =
  | "disclosure_played"
  | "grant"
  | "deny"
  | "withdraw"
  | "prior_consent";

export interface RecordingConsentInput {
  action: RecordingConsentAction;
  method?: "workspace_api" | "agent_attestation";
  idempotencyKey?: string;
  note?: string;
  disclosureAttested?: boolean;
}

export async function getCallRecording(callId: string): Promise<CallRecordingState> {
  const data = await apiGet<ApiCallRecordingState>(
    `/calls/${encodeURIComponent(callId)}/recording`
  );
  return mapCallRecordingState(data);
}

export async function recordCallConsent(
  callId: string,
  input: RecordingConsentInput
): Promise<CallRecordingState> {
  const data = await apiSend<ApiCallRecordingState>(
    `/calls/${encodeURIComponent(callId)}/recording/consent`,
    "POST",
    {
      action: input.action,
      method: input.method ?? "workspace_api",
      idempotency_key: input.idempotencyKey ?? crypto.randomUUID(),
      note: input.note ?? "",
      disclosure_attested: input.disclosureAttested ?? false,
    }
  );
  return mapCallRecordingState(data);
}

export async function startCallRecording(callId: string): Promise<{
  status: string;
  recording: CallRecordingInfo | null;
}> {
  const data = await apiSend<ApiCallRecordingStart>(
    `/calls/${encodeURIComponent(callId)}/recording/start`,
    "POST"
  );
  return {
    status: data.status,
    recording: data.recording ? mapCallRecording(data.recording) : null,
  };
}

export async function deleteCallRecording(
  callId: string
): Promise<{ status: string; recordingId: string }> {
  const data = await apiSend<ApiCallRecordingDelete>(
    `/calls/${encodeURIComponent(callId)}/recording`,
    "DELETE"
  );
  return { status: data.status, recordingId: data.recording_id };
}

// Recording media is served behind the authenticated session, so the browser
// fetches it with cookies. No storage key or carrier credential is exposed.
export function callRecordingMediaUrl(callId: string): string {
  return `${API_BASE}/calls/${encodeURIComponent(callId)}/recording/media`;
}

export function callRecordingDownloadUrl(callId: string): string {
  return `${API_BASE}/calls/${encodeURIComponent(callId)}/recording/download`;
}

export function callRecordingExportUrl(callId: string): string {
  return `${API_BASE}/calls/${encodeURIComponent(callId)}/recording/export`;
}

export async function getTelephonyStats(): Promise<TelephonyStats> {
  const data = await apiGet<ApiTelephonyStats>("/telephony/stats");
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
  return data.items.map((carrier) => ({
    provider: oneOf(
      ["Twilio", "Telnyx", "SIP trunk"] as const,
      carrier.provider,
      "Twilio"
    ),
    mode: oneOf(["live", "byok", "unconfigured"] as const, carrier.mode, "unconfigured"),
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

export async function createPhoneNumber(input: NewPhoneNumber): Promise<PhoneNumber> {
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
  return mapPhoneNumber(data);
}

export async function assignPhoneNumberAgent(
  numberId: string,
  agentId: string | null
): Promise<PhoneNumber> {
  const data = await apiSend<ApiPhoneNumber>(
    `/telephony/numbers/${encodeURIComponent(numberId)}/agent`,
    "PUT",
    { agent_id: agentId }
  );
  return mapPhoneNumber(data);
}

export async function deletePhoneNumber(numberId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/telephony/numbers/${encodeURIComponent(numberId)}`,
    "DELETE"
  );
}

export async function placeTestCall(
  numberId: string,
  toNumber: string
): Promise<PhoneCall> {
  const data = await apiSend<ApiCall>(
    `/telephony/numbers/${encodeURIComponent(numberId)}/test-call`,
    "POST",
    { to_number: toNumber },
    30_000
  );
  return mapCall(data);
}

export async function listChannels(agentId?: string): Promise<ChannelDeployment[]> {
  const query = new URLSearchParams({ limit: "100" });
  if (agentId) query.set("agent_id", agentId);
  const data = await apiGet<ApiList<ApiChannel>>(`/channels?${query}`);
  return data.items.map(mapChannel);
}

export async function getChannelStats(): Promise<ChannelStats> {
  const data = await apiGet<ApiChannelStats>("/channels/stats");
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
): Promise<ChannelDeployment> {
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
  return mapChannel(data);
}

export interface ChannelPatch {
  name?: string;
  description?: string;
  status?: ChannelDeploymentStatus;
  agentId?: string | null;
  greeting?: string;
  allowedDomains?: string[];
  config?: Record<string, unknown>;
}

export async function updateChannel(
  channelId: string,
  patch: ChannelPatch
): Promise<ChannelDeployment> {
  const body: Record<string, unknown> = {};
  if (patch.name !== undefined) body.name = patch.name;
  if (patch.description !== undefined) body.description = patch.description;
  if (patch.status !== undefined) body.status = patch.status;
  if ("agentId" in patch) body.agent_id = patch.agentId ?? null;
  if (patch.greeting !== undefined) body.greeting = patch.greeting;
  if (patch.allowedDomains !== undefined) body.allowed_domains = patch.allowedDomains;
  if (patch.config !== undefined) body.config = patch.config;
  const data = await apiSend<ApiChannel>(
    `/channels/${encodeURIComponent(channelId)}`,
    "PATCH",
    body
  );
  return mapChannel(data);
}

export async function deleteChannel(channelId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/channels/${encodeURIComponent(channelId)}`,
    "DELETE"
  );
}

export async function listCampaigns(): Promise<Campaign[]> {
  const data = await apiGet<ApiList<ApiCampaign>>("/campaigns?limit=100");
  return data.items.map(mapCampaign);
}

export async function getCampaignStats(): Promise<CampaignStats> {
  const data = await apiGet<ApiCampaignStats>("/campaigns/stats");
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
    workspaceTimezone: data.workspace_timezone ?? null,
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
  consentSource?: string;
}

export async function createCampaign(input: NewCampaign): Promise<Campaign> {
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
    consent_confirmed: input.consentConfirmed ?? false,
    ...(input.consentSource ? { consent_source: input.consentSource } : {}),
  });
  return mapCampaign(data);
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
  consentSource?: string;
}

export async function updateCampaign(
  campaignId: string,
  patch: CampaignPatch
): Promise<Campaign> {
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
  if (patch.consentSource !== undefined) body.consent_source = patch.consentSource;
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}`,
    "PATCH",
    body
  );
  return mapCampaign(data);
}

export async function deleteCampaign(campaignId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/campaigns/${encodeURIComponent(campaignId)}`,
    "DELETE"
  );
}

export async function pauseCampaign(campaignId: string): Promise<Campaign> {
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}/pause`,
    "POST",
    {}
  );
  return mapCampaign(data);
}

export async function resumeCampaign(campaignId: string): Promise<Campaign> {
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}/resume`,
    "POST",
    {}
  );
  return mapCampaign(data);
}

export async function duplicateCampaign(campaignId: string): Promise<Campaign> {
  const data = await apiSend<ApiCampaign>(
    `/campaigns/${encodeURIComponent(campaignId)}/duplicate`,
    "POST",
    {}
  );
  return mapCampaign(data);
}

export async function dialCampaign(
  campaignId: string,
  toNumber: string,
  idempotencyKey?: string
): Promise<CampaignDispatchAccepted> {
  const data = await apiSend<ApiCampaignDispatchAccepted>(
    `/campaigns/${encodeURIComponent(campaignId)}/dial`,
    "POST",
    { to_number: toNumber },
    REQUEST_TIMEOUT_MS,
    idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined
  );
  return mapDispatchAccepted(data);
}

export async function getCampaignDispatch(
  campaignId: string
): Promise<CampaignDispatchStatus> {
  const data = await apiGet<ApiCampaignDispatchStatus>(
    `/campaigns/${encodeURIComponent(campaignId)}/dispatch`
  );
  return {
    campaignId: data.campaign_id,
    progress: mapDispatchProgress(data.progress),
    jobs: data.jobs.map(mapDispatchJob),
    attempts: data.attempts.map(mapCampaignAttempt),
  };
}

export async function reconcileCampaignAttempt(
  campaignId: string,
  attemptId: number,
  resolution: CampaignAttemptResolution,
  providerCallId = "",
  note = ""
): Promise<CampaignAttempt> {
  const data = await apiSend<ApiCampaignAttempt>(
    `/campaigns/${encodeURIComponent(campaignId)}/attempts/${attemptId}/reconcile`,
    "POST",
    { resolution, provider_call_id: providerCallId, note }
  );
  return mapCampaignAttempt(data);
}

export async function updateCampaignContactConsent(
  campaignId: string,
  contactId: number,
  consentConfirmed: boolean,
  consentSource = "",
  note = ""
): Promise<CampaignContact> {
  const data = await apiSend<ApiCampaignContact>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts/${contactId}/consent`,
    "POST",
    { consent_confirmed: consentConfirmed, consent_source: consentSource, note }
  );
  return mapCampaignContact(data);
}

export async function listCampaignCalls(
  campaignId: string,
  limit = 10
): Promise<CampaignCall[]> {
  const data = await apiGet<ApiList<ApiCampaignCall>>(
    `/campaigns/${encodeURIComponent(campaignId)}/calls?limit=${limit}`
  );
  return data.items.map(mapCampaignCall);
}

export interface NewCampaignContact {
  phone: string;
  name?: string;
}

export async function importCampaignContacts(
  campaignId: string,
  contacts: NewCampaignContact[]
): Promise<CampaignContactImportResult> {
  const data = await apiSend<ApiCampaignContactImportResult>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts`,
    "POST",
    {
      contacts: contacts.map((contact) => ({
        phone: contact.phone,
        name: contact.name ?? "",
      })),
    }
  );
  return mapCampaignContactImport(data);
}

export async function importCampaignContactsCsv(
  campaignId: string,
  file: File
): Promise<CampaignContactImportResult> {
  const form = new FormData();
  form.append("file", file);
  const data = await apiUpload<ApiCampaignContactImportResult>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts/import`,
    form
  );
  return mapCampaignContactImport(data);
}

export async function previewCampaignContactsCsv(
  campaignId: string,
  file: File,
  mapping: CampaignCsvMapping,
  signal?: AbortSignal,
  options: { requestReceipt?: boolean } = {},
): Promise<CampaignCsvPreview> {
  const formData = new FormData();
  // The endpoint does not use the original filename. Avoid sending that metadata.
  formData.append("file", file, "contacts.csv");
  formData.append("mapping", JSON.stringify(mapping));
  if (options.requestReceipt) formData.append("review", "true");
  return request<CampaignCsvPreview>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts/import/preview`,
    { method: "POST", formData, timeoutMs: 60_000, signal }
  );
}

export type MappedCampaignCsvReceipt = CampaignContactImportResult & {
  campaignConsent: CampaignCsvConsent;
};

export async function importMappedCampaignContactsCsv(
  campaignId: string,
  file: File,
  mapping: CampaignCsvMapping,
  reviewReceipt: string,
): Promise<MappedCampaignCsvReceipt> {
  const formData = new FormData();
  formData.append("file", file, "contacts.csv");
  formData.append("mapping", JSON.stringify(mapping));
  formData.append("confirm", "true");
  formData.append("review_receipt", reviewReceipt);
  const data = await request<ApiCampaignContactImportResult & { campaign_consent: CampaignCsvConsent }>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts/import/mapped`,
    { method: "POST", formData, timeoutMs: 60_000 },
  );
  return { ...mapCampaignContactImport(data), campaignConsent: data.campaign_consent };
}

export async function listCampaignContacts(
  campaignId: string,
  options: { limit?: number; status?: CampaignContactStatus } = {}
): Promise<CampaignContact[]> {
  const query = new URLSearchParams({ limit: String(options.limit ?? 100) });
  if (options.status) query.set("status", options.status);
  const data = await apiGet<ApiList<ApiCampaignContact>>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts?${query}`
  );
  return data.items.map(mapCampaignContact);
}

export async function deleteCampaignContact(
  campaignId: string,
  contactId: number
): Promise<void> {
  await apiSend<Record<string, never>>(
    `/campaigns/${encodeURIComponent(campaignId)}/contacts/${contactId}`,
    "DELETE"
  );
}

export async function runCampaign(
  campaignId: string,
  limit = 5,
  idempotencyKey?: string
): Promise<CampaignDispatchAccepted> {
  const data = await apiSend<ApiCampaignDispatchAccepted>(
    `/campaigns/${encodeURIComponent(campaignId)}/run`,
    "POST",
    { limit },
    REQUEST_TIMEOUT_MS,
    idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined
  );
  return mapDispatchAccepted(data);
}

export async function listDncEntries(): Promise<DncEntry[]> {
  const data = await apiGet<ApiList<ApiDncEntry>>("/campaigns/dnc?limit=100");
  return data.items.map(mapDncEntry);
}

export interface NewDncEntry {
  phone: string;
  reason?: string;
  source?: string;
}

export async function createDncEntry(input: NewDncEntry): Promise<DncEntry> {
  const data = await apiSend<ApiDncEntry>("/campaigns/dnc", "POST", {
    phone: input.phone,
    reason: input.reason ?? "Requested removal",
    source: input.source ?? "Manual",
  });
  return mapDncEntry(data);
}

export async function deleteDncEntry(entryId: number): Promise<void> {
  await apiSend<Record<string, never>>(`/campaigns/dnc/${entryId}`, "DELETE");
}

export async function getWorkspaceAnalytics(
  days = 7
): Promise<WorkspaceAnalytics> {
  const data = await apiGet<ApiWorkspaceAnalytics>(
    `/analytics/overview?days=${days}`
  );
  return mapWorkspaceAnalytics(data);
}

export async function getAgentAnalytics(
  agentId: string,
  days = 7
): Promise<AgentAnalytics> {
  const data = await apiGet<ApiAgentAnalytics>(
    `/analytics/agents/${encodeURIComponent(agentId)}?days=${days}`
  );
  return mapAgentAnalytics(data);
}

export async function listAnalyticsAgents(days = 7): Promise<AnalyticsAgent[]> {
  const data = await apiGet<ApiAnalyticsAgent[]>(
    `/analytics/agents?days=${days}`
  );
  return data.map(mapAnalyticsAgent);
}

export async function listWebhookEndpoints(): Promise<WebhookEndpoint[]> {
  const data = await apiGet<{ items: ApiWebhookEndpoint[]; total: number }>(
    "/webhooks"
  );
  return data.items.map(mapWebhookEndpoint);
}

export async function getWebhookStats(): Promise<WebhookStats> {
  const data = await apiGet<ApiWebhookStats>("/webhooks/stats");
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
  return data.map((event) => ({
    id: event.id,
    label: event.label,
    description: event.description,
  }));
}

export async function getWebhookSigningSecret(): Promise<string | null> {
  const data = await apiGet<{ secret: string }>("/webhooks/signing-secret");
  return data.secret || null;
}

export async function rotateWebhookSigningSecret(): Promise<string | null> {
  const data = await apiSend<{ secret: string }>(
    "/webhooks/signing-secret/rotate",
    "POST",
    {}
  );
  return data.secret || null;
}

export interface NewWebhookEndpoint {
  url: string;
  description?: string;
  events: string[];
  maxRetries?: number;
}

export async function createWebhookEndpoint(
  input: NewWebhookEndpoint
): Promise<WebhookEndpoint> {
  const data = await apiSend<ApiWebhookEndpoint>("/webhooks", "POST", {
    url: input.url,
    description: input.description ?? "",
    events: input.events,
    max_retries: input.maxRetries ?? 2,
  });
  return mapWebhookEndpoint(data);
}

export async function updateWebhookEndpoint(
  endpointId: string,
  patch: Partial<Pick<WebhookEndpoint, "url" | "description" | "events" | "status" | "maxRetries">>
): Promise<WebhookEndpoint> {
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
  return mapWebhookEndpoint(data);
}

export async function deleteWebhookEndpoint(endpointId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/webhooks/${encodeURIComponent(endpointId)}`,
    "DELETE"
  );
}

export async function testWebhookEndpoint(
  endpointId: string
): Promise<WebhookTestResult> {
  const data = await apiSend<ApiWebhookTestResult>(
    `/webhooks/${encodeURIComponent(endpointId)}/test`,
    "POST",
    {},
    15_000
  );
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
  return data.items.map(mapWebhookDelivery);
}

export async function listVoices(): Promise<Voice[]> {
  const data = await apiGet<ApiList<ApiVoice>>("/voices");
  return data.items.map(mapVoice);
}

export interface NewGuardrail {
  agentId: string;
  name: string;
  kind: GuardrailKind;
  action: GuardrailAction;
  config?: Record<string, unknown>;
  enabled?: boolean;
}

export async function listGuardrails(agentId?: string): Promise<Guardrail[]> {
  const query = new URLSearchParams();
  if (agentId) query.set("agent_id", agentId);
  const suffix = query.toString() ? `?${query}` : "";
  const data = await apiGet<ApiList<ApiGuardrail>>(`/guardrails${suffix}`);
  return data.items.map(mapGuardrail);
}

export async function createGuardrail(input: NewGuardrail): Promise<Guardrail> {
  const data = await apiSend<ApiGuardrail>("/guardrails", "POST", {
    agent_id: input.agentId,
    name: input.name,
    kind: input.kind,
    action: input.action,
    config: input.config ?? {},
    enabled: input.enabled ?? true,
  });
  return mapGuardrail(data);
}

export interface GuardrailPatch {
  name?: string;
  kind?: GuardrailKind;
  action?: GuardrailAction;
  config?: Record<string, unknown>;
  enabled?: boolean;
}

export async function updateGuardrail(
  guardrailId: string,
  patch: GuardrailPatch
): Promise<Guardrail> {
  const data = await apiSend<ApiGuardrail>(
    `/guardrails/${encodeURIComponent(guardrailId)}`,
    "PATCH",
    patch
  );
  return mapGuardrail(data);
}

export async function deleteGuardrail(guardrailId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/guardrails/${encodeURIComponent(guardrailId)}`,
    "DELETE"
  );
}

export interface NewProcedure {
  agentId: string;
  name: string;
  description?: string;
  trigger?: string;
  steps?: string[];
  position?: number;
  enabled?: boolean;
}

export async function listProcedures(agentId?: string): Promise<Procedure[]> {
  const query = new URLSearchParams();
  if (agentId) query.set("agent_id", agentId);
  const suffix = query.toString() ? `?${query}` : "";
  const data = await apiGet<ApiList<ApiProcedure>>(`/procedures${suffix}`);
  return data.items.map(mapProcedure);
}

export async function createProcedure(input: NewProcedure): Promise<Procedure> {
  const data = await apiSend<ApiProcedure>("/procedures", "POST", {
    agent_id: input.agentId,
    name: input.name,
    description: input.description ?? "",
    trigger: input.trigger ?? "",
    steps: input.steps ?? [],
    position: input.position ?? 0,
    enabled: input.enabled ?? true,
  });
  return mapProcedure(data);
}

export interface ProcedurePatch {
  name?: string;
  description?: string;
  trigger?: string;
  steps?: string[];
  position?: number;
  enabled?: boolean;
}

export async function updateProcedure(
  procedureId: string,
  patch: ProcedurePatch
): Promise<Procedure> {
  const data = await apiSend<ApiProcedure>(
    `/procedures/${encodeURIComponent(procedureId)}`,
    "PATCH",
    patch
  );
  return mapProcedure(data);
}

export async function deleteProcedure(procedureId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/procedures/${encodeURIComponent(procedureId)}`,
    "DELETE"
  );
}

export async function listAgentVersions(agentId: string): Promise<Version[]> {
  const data = await apiGet<ApiList<ApiVersion>>(
    `/agents/${encodeURIComponent(agentId)}/versions`
  );
  return data.items.map(mapVersion);
}

export async function createAgentVersion(
  agentId: string,
  label: string
): Promise<Version> {
  const data = await apiSend<ApiVersion>(
    `/agents/${encodeURIComponent(agentId)}/versions`,
    "POST",
    { label }
  );
  return mapVersion(data);
}

export async function restoreAgentVersion(
  agentId: string,
  versionId: string
): Promise<Version> {
  const data = await apiSend<ApiVersion>(
    `/agents/${encodeURIComponent(agentId)}/versions/${encodeURIComponent(versionId)}/restore`,
    "POST",
    {}
  );
  return mapVersion(data);
}

export interface Workflow {
  id: string;
  agentId: string;
  schemaVersion: number;
  revision: number;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  validationIssues: WorkflowValidationIssue[];
  updatedBy: string;
  updatedAt: string;
}

function mapWorkflow(workflow: ApiWorkflow): Workflow {
  return {
    id: workflow.id,
    agentId: workflow.agent_id,
    schemaVersion: workflow.schema_version,
    revision: workflow.revision,
    nodes: workflow.nodes.map(mapWorkflowNode),
    edges: workflow.edges.map(mapWorkflowEdge),
    validationIssues: (workflow.validation_issues ?? []).map(mapWorkflowValidationIssue),
    updatedBy: workflow.updated_by,
    updatedAt: ensureUtc(workflow.updated_at),
  };
}

export async function getAgentWorkflow(agentId: string): Promise<Workflow> {
  const data = await apiGet<ApiWorkflow>(
    `/agents/${encodeURIComponent(agentId)}/workflow`
  );
  return mapWorkflow(data);
}

export async function updateAgentWorkflow(
  agentId: string,
  nodes: WorkflowNode[],
  edges: WorkflowEdge[],
  expectedRevision: number,
): Promise<Workflow> {
  if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 1) {
    throw new ApiError("The workflow revision is unavailable. Update the API before saving.", 412);
  }
  const data = await apiSend<ApiWorkflow>(
    `/agents/${encodeURIComponent(agentId)}/workflow`,
    "PUT",
    { schema_version: 2, nodes, edges, expected_revision: expectedRevision }
  );
  return mapWorkflow(data);
}

export interface NewEndUser {
  name?: string;
  email?: string;
  phone?: string;
  tags?: string[];
  metadata?: Record<string, unknown>;
}

export async function listEndUsers(query?: string): Promise<EndUser[]> {
  const params = new URLSearchParams({ limit: "100" });
  if (query?.trim()) params.set("q", query.trim());
  const data = await apiGet<ApiList<ApiEndUser>>(`/end-users?${params}`);
  return data.items.map(mapEndUser);
}

export async function createEndUser(input: NewEndUser): Promise<EndUser> {
  const data = await apiSend<ApiEndUser>("/end-users", "POST", {
    name: input.name ?? "Anonymous",
    email: input.email ?? "",
    phone: input.phone ?? "",
    tags: input.tags ?? [],
    metadata: input.metadata ?? {},
  });
  return mapEndUser(data);
}

export interface EndUserPatch {
  name?: string;
  email?: string;
  phone?: string;
  tags?: string[];
  metadata?: Record<string, unknown>;
}

export async function updateEndUser(
  userId: string,
  patch: EndUserPatch
): Promise<EndUser> {
  const data = await apiSend<ApiEndUser>(
    `/end-users/${encodeURIComponent(userId)}`,
    "PATCH",
    patch
  );
  return mapEndUser(data);
}

export async function deleteEndUser(userId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/end-users/${encodeURIComponent(userId)}`,
    "DELETE"
  );
}

export interface IssueFilters {
  status?: IssueStatus;
  severity?: IssueSeverity;
  agentId?: string;
}

export async function listIssues(filters: IssueFilters = {}): Promise<Issue[]> {
  const params = new URLSearchParams({ limit: "100" });
  if (filters.status) params.set("status", filters.status);
  if (filters.severity) params.set("severity", filters.severity);
  if (filters.agentId) params.set("agent_id", filters.agentId);
  const data = await apiGet<ApiList<ApiIssue>>(`/issues?${params}`);
  return data.items.map(mapIssue);
}

export async function getIssueStats(): Promise<IssueStats> {
  return mapIssueStats(await apiGet<ApiIssueStats>("/issues/stats"));
}

export interface NewIssue {
  title: string;
  description?: string;
  agentId?: string | null;
  conversationId?: string | null;
  severity?: IssueSeverity;
  assignee?: string;
}

export async function createIssue(input: NewIssue): Promise<Issue> {
  const data = await apiSend<ApiIssue>("/issues", "POST", {
    title: input.title,
    description: input.description ?? "",
    agent_id: input.agentId ?? null,
    conversation_id: input.conversationId ?? null,
    severity: input.severity ?? "medium",
    assignee: input.assignee ?? "",
  });
  return mapIssue(data);
}

export interface IssuePatch {
  title?: string;
  description?: string;
  severity?: IssueSeverity;
  status?: IssueStatus;
  assignee?: string;
}

export async function updateIssue(
  issueId: string,
  patch: IssuePatch
): Promise<Issue> {
  const data = await apiSend<ApiIssue>(
    `/issues/${encodeURIComponent(issueId)}`,
    "PATCH",
    patch
  );
  return mapIssue(data);
}

export async function deleteIssue(issueId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/issues/${encodeURIComponent(issueId)}`,
    "DELETE"
  );
}

export interface NewIntegration {
  provider: string;
  name: string;
  config?: Record<string, unknown>;
  credentials?: Record<string, string>;
}

export async function listIntegrations(): Promise<Integration[]> {
  const data = await apiGet<ApiList<ApiIntegration>>("/integrations");
  return data.items.map(mapIntegration);
}

export async function createIntegration(
  input: NewIntegration
): Promise<Integration> {
  const data = await apiSend<ApiIntegration>("/integrations", "POST", {
    provider: input.provider,
    name: input.name,
    config: input.config ?? {},
    credentials: input.credentials ?? {},
  });
  return mapIntegration(data);
}

export interface IntegrationPatch {
  name?: string;
  config?: Record<string, unknown>;
  credentials?: Record<string, string>;
  status?: Integration["status"];
}

export async function updateIntegration(
  integrationId: string,
  patch: IntegrationPatch
): Promise<Integration> {
  const data = await apiSend<ApiIntegration>(
    `/integrations/${encodeURIComponent(integrationId)}`,
    "PATCH",
    patch
  );
  return mapIntegration(data);
}

export interface IntegrationTestResult {
  integration: Integration;
  ok: boolean;
  detail: string;
}

export async function testIntegration(
  integrationId: string
): Promise<IntegrationTestResult> {
  const data = await apiSend<{
    integration: ApiIntegration;
    ok: boolean;
    detail: string;
  }>(
    `/integrations/${encodeURIComponent(integrationId)}/test`,
    "POST",
    {},
    30_000
  );
  return {
    integration: mapIntegration(data.integration),
    ok: data.ok,
    detail: data.detail,
  };
}

export interface IntegrationSyncSummary {
  provider: string;
  ok: boolean;
  summary: string;
  counts: Record<string, number>;
  durationMs: number;
  error: string | null;
  finishedAt: string;
}

export interface IntegrationSyncResult {
  integration: Integration;
  sync: IntegrationSyncSummary;
}

interface ApiIntegrationSyncSummary {
  provider: string;
  ok: boolean;
  summary: string;
  counts: Record<string, number>;
  duration_ms: number;
  error: string | null;
  finished_at: string;
}

interface ApiIntegrationSyncResult {
  integration: ApiIntegration;
  sync: ApiIntegrationSyncSummary;
}

function mapIntegrationSync(
  summary: ApiIntegrationSyncSummary
): IntegrationSyncSummary {
  return {
    provider: summary.provider,
    ok: summary.ok,
    summary: summary.summary,
    counts: summary.counts ?? {},
    durationMs: summary.duration_ms,
    error: summary.error,
    finishedAt: ensureUtc(summary.finished_at),
  };
}

export async function syncIntegration(
  integrationId: string
): Promise<IntegrationSyncResult> {
  const data = await apiSend<ApiIntegrationSyncResult>(
    `/integrations/${encodeURIComponent(integrationId)}/sync`,
    "POST",
    {},
    60_000
  );
  return {
    integration: mapIntegration(data.integration),
    sync: mapIntegrationSync(data.sync),
  };
}

export async function getIntegrationSync(
  integrationId: string
): Promise<IntegrationSyncResult | null> {
  try {
    const data = await apiGet<ApiIntegrationSyncResult>(
      `/integrations/${encodeURIComponent(integrationId)}/sync`,
      30_000
    );
    return {
      integration: mapIntegration(data.integration),
      sync: mapIntegrationSync(data.sync),
    };
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export async function deleteIntegration(integrationId: string): Promise<void> {
  await apiSend<Record<string, never>>(
    `/integrations/${encodeURIComponent(integrationId)}`,
    "DELETE"
  );
}
