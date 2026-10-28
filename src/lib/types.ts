export type AgentStatus = "active" | "draft" | "paused";
export type AgentColor = "amber" | "violet" | "emerald" | "blue" | "rose" | "stone";
export type Channel = "Web" | "Phone" | "WhatsApp" | "SMS" | "Slack";
export type Sentiment = "positive" | "neutral" | "negative";

export interface AgentMetrics {
  conversations: number;
  conversationsChange: number;
  successRate: number;
  avgDurationSec: number;
  totalCost: number;
  avgCost: number;
  llmCost: number;
  csat: number;
}

export interface AgentSetup {
  voice: boolean;
  prompt: boolean;
  knowledge: boolean;
  tools: boolean;
  test: boolean;
}

export interface Agent {
  id: string;
  name: string;
  description: string;
  initials: string;
  color: AgentColor;
  status: AgentStatus;
  updatedAt: string;
  voiceId: string;
  voiceName: string;
  llmProvider: string;
  llmModel: string;
  language: string;
  tags: string[];
  firstMessage: string;
  systemPrompt: string;
  metrics: AgentMetrics;
  setup: AgentSetup;
}

export type TranscriptRole = "agent" | "user" | "tool" | "system";

export interface TranscriptItem {
  id: string;
  role: TranscriptRole;
  text: string;
  time: string;
  toolName?: string;
  toolStatus?: "success" | "error" | "pending";
  latencyMs?: number;
}

export interface Conversation {
  id: string;
  agentId: string;
  agentName: string;
  userName: string;
  userEmail: string;
  channel: Channel;
  outcome: string;
  sentiment: Sentiment;
  durationSec: number;
  cost: number;
  llmCost: number;
  startedAt: string;
  dateGroup: "Today" | "Yesterday" | "Earlier";
  summary: string;
  tags: string[];
  score: number;
  transcript: TranscriptItem[];
  evaluation: {
    taskCompletion: number;
    tone: number;
    accuracy: number;
  };
}

export interface Voice {
  id: string;
  name: string;
  provider: string;
  language: string;
  locale: string;
  description: string;
  tags: string[];
  color: AgentColor;
  sampleRate: string;
  cloned?: boolean;
}

export type DocumentStatus = "indexed" | "processing" | "failed";

export interface KnowledgeDocument {
  id: string;
  name: string;
  type: "PDF" | "URL" | "CSV" | "Markdown" | "Text" | "HTML";
  size: string;
  chunks: number;
  tokens: string;
  status: DocumentStatus;
  updatedAt: string;
  usedBy: string;
}

export interface Tool {
  id: string;
  name: string;
  kind: "webhook" | "system";
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "-";
  endpoint: string;
  description: string;
  usage: number;
  status: "ready" | "error";
  schema?: string;
}

export interface PhoneNumber {
  id: string;
  number: string;
  label: string;
  provider: "Twilio" | "Telnyx" | "SIP trunk";
  region: string;
  agentId: string | null;
  agentName?: string | null;
  status: "active" | "paused" | "provisioning";
  inbound: number;
  monthly: string;
}

export type CallDirection = "inbound" | "outbound";
export type CallStatus = "in_progress" | "completed" | "missed" | "voicemail" | "failed";

export interface PhoneCall {
  id: string;
  phoneNumberId: string;
  phoneNumber: string;
  agentId: string | null;
  agentName: string | null;
  direction: CallDirection;
  fromNumber: string;
  toNumber: string;
  status: CallStatus;
  outcome: string;
  sentiment: Sentiment;
  durationSec: number;
  cost: number;
  summary: string;
  recordingUrl: string;
  conversationId: string | null;
  startedAt: string;
}

export interface TelephonyStats {
  numbers: number;
  active: number;
  paused: number;
  provisioning: number;
  inbound7d: number;
  outbound7d: number;
  callsLogged: number;
  connectRate: number;
  avgDurationSec: number;
  totalCost: number;
}

export interface TelephonyCarrier {
  provider: "Twilio" | "Telnyx" | "SIP trunk";
  mode: "live" | "byok" | "demo";
  connected: boolean;
  numbers: number;
  detail: string;
}

export type TestStatus = "passed" | "failed" | "not_run";
export type TestType = "scenario" | "tool" | "guardrail";

export interface AgentTest {
  id: string;
  agentId: string;
  agentName?: string | null;
  name: string;
  description: string;
  type: "Scenario" | "Tool" | "Guardrail";
  status: TestStatus;
  passRate: number;
  runs: number;
  lastRun: string;
  lastRunAt?: string | null;
  scenario: string[];
  successCriteria: string[];
  forbiddenPhrases: string[];
  expectedTools: string[];
}

export interface TestCheck {
  label: string;
  passed: boolean;
  detail: string;
}

export interface TestTranscriptTurn {
  role: "agent" | "user" | "tool";
  text: string;
}

export interface TestRun {
  id: string;
  testId: string;
  testName: string;
  agentId: string;
  agentName: string | null;
  status: "passed" | "failed" | "error";
  score: number;
  turns: number;
  latencyMs: number;
  checks: TestCheck[];
  transcript: TestTranscriptTurn[];
  error: string;
  startedAt: string;
  completedAt: string;
}

export interface TestStats {
  suite: number;
  passing: number;
  failing: number;
  notRun: number;
  runs7d: number;
  avgPassRate: number;
  avgLatencyMs: number;
}

export interface TestBatchResult {
  runs: TestRun[];
  total: number;
  passed: number;
  failed: number;
  tookMs: number;
}

export type ChannelDeploymentKind =
  | "web"
  | "phone"
  | "whatsapp"
  | "sms"
  | "slack"
  | "email"
  | "telegram"
  | "teams";
export type ChannelDeploymentStatus = "live" | "setup" | "paused";

export interface ChannelDeployment {
  id: string;
  kind: ChannelDeploymentKind;
  name: string;
  description: string;
  status: ChannelDeploymentStatus;
  agentId: string | null;
  agentName: string | null;
  conversations24h: number;
  firstResponseMs: number;
  liveSince: string | null;
  uptime: number;
  errorRate: number;
  greeting: string;
  allowedDomains: string[];
  config: Record<string, unknown>;
  lastEventAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface ChannelStats {
  total: number;
  live: number;
  setup: number;
  paused: number;
  conversations24h: number;
  avgFirstResponseMs: number;
}

export interface Issue {
  id: string;
  title: string;
  description: string;
  severity: "low" | "medium" | "high";
  status: "open" | "investigating" | "resolved";
  owner: string;
  createdAt: string;
  conversationId?: string;
}

export interface EndUser {
  id: string;
  name: string;
  email: string;
  channel: Channel;
  conversations: number;
  lastSeen: string;
  tags: string[];
  sentiment: Sentiment;
}

export interface Version {
  id: string;
  label: string;
  branch: string;
  author: string;
  createdAt: string;
  status: "published" | "draft" | "archived";
  changes: string[];
}

export interface Procedure {
  id: string;
  name: string;
  description: string;
  trigger: string;
  steps: number;
  updatedAt: string;
  status: "active" | "draft";
}

export interface Integration {
  id: string;
  name: string;
  description: string;
  category: string;
  connected: boolean;
  color: string;
  initials: string;
}

export type CampaignStatus = "draft" | "scheduled" | "running" | "paused" | "completed";

export interface Campaign {
  id: string;
  name: string;
  agentId: string;
  agentName: string | null;
  status: CampaignStatus;
  contacts: number;
  completed: number;
  connected: number;
  connectRate: number;
  meetingsBooked: number;
  startDate: string | null;
  callingWindowStart: number;
  callingWindowEnd: number;
  maxAttempts: number;
  retryDelaysMinutes: number[];
  consentConfirmed: boolean;
  dncSyncedAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface CampaignStats {
  total: number;
  active: number;
  scheduled: number;
  paused: number;
  draft: number;
  completed: number;
  contacts: number;
  reached: number;
  avgConnectRate: number;
  meetingsBooked: number;
  dncEntries: number;
}

export interface CampaignCall {
  id: string;
  phoneNumber: string;
  agentId: string | null;
  agentName: string | null;
  toNumber: string;
  status: CallStatus;
  outcome: string;
  sentiment: Sentiment;
  durationSec: number;
  cost: number;
  startedAt: string;
}

export interface DncEntry {
  id: number;
  phone: string;
  reason: string;
  source: string;
  createdAt: string;
}

export type AnalyticsMetricKind =
  | "count"
  | "currency"
  | "seconds"
  | "percent"
  | "rating";

export interface AnalyticsStat {
  key: string;
  label: string;
  value: number;
  kind: AnalyticsMetricKind;
  delta: number;
  positive: boolean;
  history: number[];
}

export interface AnalyticsPoint {
  date: string;
  label: string;
  conversations: number;
  calls: number;
  cost: number;
  llmCost: number;
  avgDurationSec: number;
  successRate: number;
  csat: number;
}

export interface AnalyticsOutcome {
  label: string;
  value: number;
}

export interface AnalyticsSentiment {
  positive: number;
  neutral: number;
  negative: number;
}

export interface AnalyticsTopic {
  label: string;
  count: number;
  change: number;
}

export interface AnalyticsEvaluation {
  id: string;
  userName: string;
  agentId: string;
  agentName: string;
  outcome: string;
  sentiment: Sentiment;
  summary: string;
  score: number;
  startedAt: string;
}

export interface AnalyticsCostSlice {
  label: string;
  value: number;
  amount: number;
}

export interface AnalyticsLatency {
  sttMs: number;
  llmMs: number;
  ttsMs: number;
  totalMs: number;
}

export interface AnalyticsSummary {
  conversations: number;
  conversationsChange: number;
  successRate: number;
  successChange: number;
  avgDurationSec: number;
  durationChange: number;
  totalCost: number;
  costChange: number;
  avgCost: number;
  avgCostChange: number;
  llmCost: number;
  llmCostChange: number;
  avgLlmCost: number;
  avgLlmCostChange: number;
  csat: number;
  csatChange: number;
  calls: number;
  connectedCalls: number;
  connectRate: number;
  callsCost: number;
  activeConversations: number;
  liveAgents: number;
  tests: number;
  testPassRate: number;
  tools: number;
  toolErrorRate: number;
  channels: number;
  channelConversations24h: number;
  campaignsActive: number;
  campaignReached: number;
  campaignMeetings: number;
}

export interface AnalyticsAgent {
  id: string;
  name: string;
  initials: string;
  color: AgentColor;
  status: AgentStatus;
  conversations: number;
  successRate: number;
  avgDurationSec: number;
  totalCost: number;
  avgCost: number;
  llmCost: number;
  csat: number;
  sentiment: AnalyticsSentiment;
  trend: number[];
}

export interface WorkspaceAnalytics {
  days: number;
  generatedAt: string;
  summary: AnalyticsSummary;
  series: AnalyticsPoint[];
  stats: AnalyticsStat[];
  byAgent: AnalyticsAgent[];
  outcomes: AnalyticsOutcome[];
  sentiment: AnalyticsSentiment;
  topics: AnalyticsTopic[];
  evaluations: AnalyticsEvaluation[];
}

export interface AgentAnalytics {
  days: number;
  generatedAt: string;
  agentId: string;
  agentName: string;
  status: AgentStatus;
  summary: AnalyticsSummary;
  series: AnalyticsPoint[];
  stats: AnalyticsStat[];
  outcomes: AnalyticsOutcome[];
  sentiment: AnalyticsSentiment;
  topics: AnalyticsTopic[];
  evaluations: AnalyticsEvaluation[];
  costBreakdown: AnalyticsCostSlice[];
  latency: AnalyticsLatency;
}

export type WebhookStatus = "active" | "paused";
export type WebhookHealth = "healthy" | "failing";
export type WebhookDeliveryStatus = "success" | "failed";

export interface WebhookEndpoint {
  id: string;
  url: string;
  description: string;
  events: string[];
  status: WebhookStatus;
  health: WebhookHealth;
  maxRetries: number;
  failureCount: number;
  deliveries7d: number;
  successRate: number;
  lastDeliveryAt: string | null;
  lastError: string;
  createdAt: string;
  updatedAt: string;
}

export interface WebhookDelivery {
  id: number;
  endpointId: string;
  event: string;
  status: WebhookDeliveryStatus;
  statusCode: number | null;
  attempts: number;
  latencyMs: number;
  responseBody: string;
  error: string;
  createdAt: string;
}

export interface WebhookStats {
  endpoints: number;
  active: number;
  paused: number;
  failing: number;
  deliveries7d: number;
  successRate: number;
  lastDeliveryAt: string | null;
}

export interface WebhookEventInfo {
  id: string;
  label: string;
  description: string;
}

export interface WebhookTestResult {
  endpointId: string;
  delivery: WebhookDelivery;
}

export type WorkflowNodeKind = "trigger" | "agent" | "tool" | "logic" | "transfer" | "end";

export interface WorkflowNode {
  id: string;
  kind: WorkflowNodeKind;
  title: string;
  subtitle: string;
  x: number;
  y: number;
  config: Record<string, string>;
}

export interface WorkflowEdge {
  id: string;
  from: string;
  to: string;
  label?: string;
}
