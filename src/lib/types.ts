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
  temperature: number;
  tags: string[];
  firstMessage: string;
  systemPrompt: string;
  metrics: AgentMetrics;
  setup: AgentSetup;
}

export type TranscriptRole = "agent" | "user" | "tool" | "system";

export type AgentDirectoryEntry = Pick<Agent, "id" | "name" | "initials" | "color" | "status">;

export interface TranscriptItem {
  id: string;
  role: TranscriptRole;
  text: string;
  time: string;
  toolName?: string;
  toolStatus?: "success" | "error" | "pending";
  guardrailAction?: "block" | "warn" | "redact";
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
  gender: string;
  description: string;
}

export type DocumentStatus = "indexed" | "processing" | "failed";
export type KnowledgeJobStatus = "queued" | "running" | "completed" | "failed";
export type KnowledgeJobOperation = "create" | "update" | "reindex";

export interface KnowledgeJob {
  id: string;
  documentId: string;
  operation: KnowledgeJobOperation;
  status: KnowledgeJobStatus;
  documentRevision: number;
  attempts: number;
  maxAttempts: number;
  error: string;
  retryable: boolean;
  createdAt: string;
  updatedAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  availableAt: string;
}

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
  job: KnowledgeJob | null;
}

export interface KnowledgeSubmission {
  document: KnowledgeDocument;
  job: KnowledgeJob | null;
}

export type KnowledgeIndexStatus = "building" | "ready" | "failed";

export interface KnowledgeIndexVersion {
  id: string;
  status: KnowledgeIndexStatus;
  active: boolean;
  provider: string;
  model: string;
  modelRevision: string;
  dimensions: number;
  documentCount: number;
  chunkCount: number;
  tokenCount: number;
  failureReason: string;
  createdAt: string;
  readyAt: string | null;
}

export interface KnowledgeIndexState {
  activeVersionId: string | null;
  activeVersionStale: boolean;
  buildingJobId: string | null;
  rebuildRequested: boolean;
  versions: KnowledgeIndexVersion[];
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

export type TwilioVoiceStartupState = "unobserved" | "not_answered" | "answered" | "agent_ready";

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
  voiceStartup?: TwilioVoiceStartupState;
  startedAt: string;
}

export type RecordingPolicyStatus =
  | "disabled"
  | "blocked"
  | "awaiting_disclosure"
  | "awaiting_consent"
  | "ready"
  | "started"
  | "withdrawn"
  | "failed";

export interface CallRecordingPolicyInfo {
  enabled: boolean;
  mode: string;
  status: RecordingPolicyStatus;
  blockedReason: string;
  disclosureText: string;
  disclosureRequired: boolean;
  consentRequired: boolean;
  consentMethods: string[];
  disclosurePlayedAt: string | null;
  consentGrantedAt: string | null;
  consentWithdrawnAt: string | null;
  captureStartedAt: string | null;
}

export interface CallRecordingConsentEvent {
  eventType: string;
  method: string;
  actorType: string;
  occurredAt: string;
  note: string;
}

export interface CallRecordingInfo {
  id: string;
  status: string;
  channels: string;
  format: string;
  durationSec: number;
  sizeBytes: number;
  requestedAt: string;
  availableAt: string | null;
  expiresAt: string | null;
  deletedAt: string | null;
  failureReason: string;
  deletionStatus: string;
  canPlay: boolean;
  canDownload: boolean;
  canExport: boolean;
  canDelete: boolean;
}

export interface CallRecordingState {
  callId: string;
  policy: CallRecordingPolicyInfo;
  recording: CallRecordingInfo | null;
  consentEvents: CallRecordingConsentEvent[];
  legacyRecordingUrl: string;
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
  mode: "live" | "byok" | "unconfigured";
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
  releaseId: string | null;
  configurationDigest: string;
  target: string;
  toolMode: string;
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
  skipped: number;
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

export type IssueSeverity = "low" | "medium" | "high" | "critical";
export type IssueStatus = "open" | "investigating" | "resolved" | "ignored";

export interface Issue {
  id: string;
  title: string;
  description: string;
  agentId: string | null;
  conversationId: string | null;
  severity: IssueSeverity;
  status: IssueStatus;
  assignee: string;
  resolvedAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface IssueStats {
  total: number;
  open: number;
  investigating: number;
  resolved: number;
  ignored: number;
  critical: number;
  high: number;
}

export interface EndUser {
  id: string;
  name: string;
  email: string;
  phone: string;
  tags: string[];
  metadata: Record<string, unknown>;
  firstSeenAt: string;
  lastSeenAt: string;
  createdAt: string;
}

export interface Version {
  id: string;
  agentId: string;
  version: number;
  label: string;
  snapshot: Record<string, unknown>;
  createdBy: string;
  createdAt: string;
}

export interface Procedure {
  id: string;
  agentId: string;
  name: string;
  description: string;
  trigger: string;
  steps: string[];
  position: number;
  enabled: boolean;
  createdAt: string;
  updatedAt: string;
}

export type GuardrailKind = "blocklist" | "topic" | "pii" | "length" | "custom";
export type GuardrailAction = "block" | "warn" | "redact";

export interface Guardrail {
  id: string;
  agentId: string;
  name: string;
  kind: GuardrailKind;
  action: GuardrailAction;
  config: Record<string, unknown>;
  enabled: boolean;
  createdAt: string;
  updatedAt: string;
}

export interface Integration {
  id: string;
  provider: string;
  name: string;
  status: "connected" | "disconnected" | "error";
  config: Record<string, unknown>;
  hasCredentials: boolean;
  readiness: { ready: boolean; reason: string | null } | null;
  lastSyncedAt: string | null;
  createdAt: string;
  updatedAt: string;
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
  consentSource: string;
  consentConfirmedAt: string | null;
  consentConfirmedBy: string;
  consentWithdrawnAt: string | null;
  pauseReason: string;
  pausedAt: string | null;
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
  workspaceTimezone: string | null;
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

export type CampaignContactStatus =
  | "pending"
  | "dialed"
  | "in_progress"
  | "dialing"
  | "ambiguous"
  | "completed"
  | "dnc"
  | "failed";

export interface CampaignContact {
  id: number;
  campaignId: string;
  phone: string;
  name: string;
  status: CampaignContactStatus;
  attempts: number;
  lastAttemptAt: string | null;
  lastCallId: string | null;
  lastOutcome: string;
  nextAttemptAt: string | null;
  consentConfirmed: boolean | null;
  consentSource: string;
  consentConfirmedAt: string | null;
  consentConfirmedBy: string;
  consentNote: string;
  consentWithdrawnAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface CampaignContactImportResult {
  imported: number;
  skipped: number;
  invalid: number;
  dnc: number;
  total: number;
}

export type CampaignJobStatus =
  | "queued"
  | "claimed"
  | "dialing"
  | "accepted"
  | "ambiguous"
  | "blocked"
  | "terminal"
  | "cancelled";

export interface CampaignDispatchJob {
  id: string;
  contactId: number | null;
  kind: string;
  status: CampaignJobStatus;
  attemptCount: number;
  eligibleAt: string;
  dispatchedAt: string | null;
  pauseReason: string;
  lastError: string;
  updatedAt: string;
}

export interface CampaignDispatchProgress {
  queued: number;
  claimed: number;
  dialing: number;
  accepted: number;
  ambiguous: number;
  blocked: number;
  terminal: number;
  cancelled: number;
  attempts: Record<string, number>;
  nextEligibleAt: string | null;
  lastError: string;
  pauseReason: string;
}

export type CampaignAttemptStatus =
  | "claimed"
  | "dialing"
  | "accepted"
  | "ambiguous"
  | "terminal"
  | "cancelled";

export interface CampaignAttempt {
  id: number;
  campaignId: string;
  contactId: number;
  phone: string;
  name: string;
  attemptNumber: number;
  status: CampaignAttemptStatus;
  outcome: string;
  error: string;
  providerCallId: string;
  callId: string | null;
  callStatus: string | null;
  carrierRequestState: string | null;
  dialedAt: string | null;
  acceptedAt: string | null;
  endedAt: string | null;
  reconciledAt: string | null;
  reconciledBy: string;
}

export interface CampaignDispatchStatus {
  campaignId: string;
  progress: CampaignDispatchProgress;
  jobs: CampaignDispatchJob[];
  attempts: CampaignAttempt[];
}

export interface CampaignDispatchAccepted {
  runId: string;
  campaignId: string;
  action: string;
  status: string;
  enqueued: number;
  skipped: number;
  jobIds: string[];
  skipReasons: Record<string, number>;
  contactId: number | null;
  duplicate: boolean;
  replayed: boolean;
  campaign: Campaign;
}

export type CampaignAttemptResolution = "no_call" | "call_placed" | "cancelled";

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
  available: boolean;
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
export type WebhookDeliveryStatus = "success" | "failed" | "queued" | "running" | "blocked" | "cancelled";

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
  id: number | string;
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

export type CallerTextOperator = "contains" | "equals" | "starts_with" | "ends_with";

export type ToolValueOperator =
  | "equals"
  | "not_equals"
  | "contains"
  | "greater_than"
  | "greater_or_equal"
  | "less_than"
  | "less_or_equal"
  | "exists";

export interface CallerTextCondition {
  type: "caller_text";
  operator: CallerTextOperator;
  value: string;
  case_sensitive?: boolean;
}

export interface ToolResultCondition {
  type: "tool_result";
  tool: string;
  status?: "success" | "error" | null;
  field?: string | null;
  operator: ToolValueOperator;
  value?: string | number | boolean | null;
}

export interface AlwaysCondition {
  type: "always";
}

export type WorkflowCondition = CallerTextCondition | ToolResultCondition | AlwaysCondition;

export interface WorkflowValidationIssue {
  severity: "error" | "warning";
  code: string;
  message: string;
  nodeId?: string | null;
  edgeId?: string | null;
}

export interface WorkflowNode {
  id: string;
  kind: WorkflowNodeKind;
  title: string;
  subtitle: string;
  x: number;
  y: number;
  config: Record<string, unknown>;
}

export interface WorkflowEdge {
  id: string;
  from: string;
  to: string;
  label?: string;
  priority: number;
  condition?: WorkflowCondition | null;
}

export type DataPurgeScope =
  | "conversations"
  | "end_users"
  | "campaigns"
  | "knowledge"
  | "all";

export interface DataRetention {
  workspaceId: string;
  workspaceName: string;
  retentionDays: number;
  recordingEnabled: boolean;
  recordingConsentMode: string;
  recordingRetentionDays: number;
  recordingDisclosureText: string;
  storage: string;
  updatedAt: string;
}

export interface DataPurgeResult {
  scope: DataPurgeScope;
  deleted: Record<string, number>;
  unlinked: Record<string, number>;
  deletedTotal: number;
  purgedAt: string;
}

export interface WorkspaceDataExportSummary {
  schemaVersion: string;
  generatedAt: string;
  workspaceId: string;
  counts: Record<string, number>;
}
