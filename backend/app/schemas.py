from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AgentStatus = Literal["active", "draft", "paused"]
AgentColor = Literal["amber", "violet", "emerald", "blue", "rose", "stone"]
Channel = Literal["Web", "Phone", "WhatsApp", "SMS", "Slack"]
Sentiment = Literal["positive", "neutral", "negative"]
TranscriptRole = Literal["agent", "user", "tool", "system"]

SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


class AgentMetrics(BaseModel):
    conversations: int = 0
    conversations_change: float = 0
    success_rate: float = 0
    avg_duration_sec: float = 0
    total_cost: float = 0
    avg_cost: float = 0
    llm_cost: float = 0
    csat: float = 0


class AgentSetup(BaseModel):
    voice: bool = False
    prompt: bool = False
    knowledge: bool = False
    tools: bool = False
    test: bool = False


class AgentCore(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=1000)
    color: AgentColor = "stone"
    status: AgentStatus = "draft"
    voice_id: str = Field(default="", max_length=64)
    voice_name: str = Field(default="", max_length=64)
    llm_provider: str = Field(default="Local / vLLM", max_length=80)
    llm_model: str = Field(default="Qwen 3 8B", max_length=80)
    language: str = Field(default="English (US)", max_length=40)
    temperature: float = Field(default=0.6, ge=0, le=2)
    tags: list[str] = Field(default_factory=list, max_length=12)
    first_message: str = Field(default="", max_length=2000)
    system_prompt: str = Field(default="", max_length=20000)


class AgentCreate(AgentCore):
    id: str | None = Field(default=None, pattern=SLUG_PATTERN, max_length=64)


class AgentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=1000)
    color: AgentColor | None = None
    status: AgentStatus | None = None
    voice_id: str | None = Field(default=None, max_length=64)
    voice_name: str | None = Field(default=None, max_length=64)
    llm_provider: str | None = Field(default=None, max_length=80)
    llm_model: str | None = Field(default=None, max_length=80)
    language: str | None = Field(default=None, max_length=40)
    temperature: float | None = Field(default=None, ge=0, le=2)
    tags: list[str] | None = Field(default=None, max_length=12)
    first_message: str | None = Field(default=None, max_length=2000)
    system_prompt: str | None = Field(default=None, max_length=20000)
    setup: AgentSetup | None = None


class AgentRead(AgentCore):
    model_config = ConfigDict(from_attributes=True)

    id: str
    initials: str
    metrics: AgentMetrics
    setup: AgentSetup
    created_at: datetime
    updated_at: datetime


class AgentList(BaseModel):
    items: list[AgentRead]
    total: int
    limit: int
    offset: int


class AgentDirectoryEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    initials: str
    color: str
    status: AgentStatus


class DuplicateAgentRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)


class TranscriptItem(BaseModel):
    id: str = Field(max_length=64)
    role: TranscriptRole
    text: str = Field(max_length=8000)
    time: str = Field(default="0:00", max_length=16)
    tool_name: str | None = Field(default=None, max_length=80)
    tool_status: Literal["success", "error", "pending"] | None = None
    guardrail_action: Literal["block", "warn", "redact"] | None = None
    latency_ms: int | None = Field(default=None, ge=0)


class Evaluation(BaseModel):
    task_completion: float = Field(default=0, ge=0, le=100)
    tone: float = Field(default=0, ge=0, le=100)
    accuracy: float = Field(default=0, ge=0, le=100)


class ConversationCreate(BaseModel):
    id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    agent_id: str = Field(max_length=64)
    user_name: str = Field(default="Anonymous", max_length=120)
    user_email: str = Field(default="", max_length=200)
    channel: Channel = "Web"
    outcome: str = Field(default="In progress", max_length=40)
    sentiment: Sentiment = "neutral"
    duration_sec: int = Field(default=0, ge=0)
    cost: float = Field(default=0, ge=0)
    llm_cost: float = Field(default=0, ge=0)
    started_at: datetime | None = None
    summary: str = Field(default="", max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=12)
    score: float = Field(default=0, ge=0, le=100)
    transcript: list[TranscriptItem] = Field(default_factory=list)
    evaluation: Evaluation = Field(default_factory=Evaluation)


class ConversationUpdate(BaseModel):
    outcome: str | None = Field(default=None, max_length=40)
    sentiment: Sentiment | None = None
    summary: str | None = Field(default=None, max_length=4000)
    tags: list[str] | None = Field(default=None, max_length=12)
    score: float | None = Field(default=None, ge=0, le=100)
    transcript: list[TranscriptItem] | None = None
    evaluation: Evaluation | None = None


class ConversationRead(ConversationCreate):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_name: str
    started_at: datetime
    created_at: datetime


class ConversationList(BaseModel):
    items: list[ConversationRead]
    total: int
    limit: int
    offset: int


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    agent_name: str
    user_name: str
    channel: Channel
    outcome: str
    duration_sec: int
    cost: float
    started_at: datetime
    summary: str


class ConversationInboxItem(ConversationSummary):
    user_email: str
    sentiment: Sentiment
    llm_cost: float
    tags: list[str]
    score: float
    evaluation: Evaluation


class ConversationInboxPage(BaseModel):
    items: list[ConversationInboxItem]
    total: int
    limit: int
    offset: int


DocumentType = Literal["PDF", "URL", "CSV", "Markdown", "Text", "HTML"]
DocumentStatus = Literal["indexed", "processing", "failed"]
KnowledgeJobStatus = Literal["queued", "running", "completed", "failed"]
KnowledgeJobOperation = Literal["create", "update", "reindex"]


class KnowledgeJobRead(BaseModel):
    id: str
    document_id: str
    operation: KnowledgeJobOperation
    status: KnowledgeJobStatus
    document_revision: int
    attempts: int
    max_attempts: int
    error: str
    retryable: bool = False
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    available_at: datetime


class KnowledgeJobList(BaseModel):
    items: list[KnowledgeJobRead]
    total: int
    limit: int
    offset: int


class KnowledgeDocumentCreate(BaseModel):
    id: str | None = Field(
        default=None,
        pattern=r"^(doc_[a-z0-9]+|[a-z0-9][a-z0-9_-]{0,63})$",
    )
    name: str = Field(min_length=1, max_length=240)
    type: DocumentType = "Text"
    content: str = Field(min_length=1, max_length=2_000_000)
    agent_ids: list[str] = Field(default_factory=list, max_length=32)


class KnowledgeDocumentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    type: DocumentType | None = None
    content: str | None = Field(default=None, min_length=1, max_length=2_000_000)
    agent_ids: list[str] | None = Field(default=None, max_length=32)


class KnowledgeDocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    type: DocumentType
    size_bytes: int
    chunks_count: int
    tokens_count: int
    status: DocumentStatus
    agent_ids: list[str]
    agent_names: list[str]
    latest_job: KnowledgeJobRead | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentDetail(KnowledgeDocumentRead):
    content: str


class KnowledgeDocumentList(BaseModel):
    items: list[KnowledgeDocumentRead]
    total: int
    limit: int
    offset: int


class KnowledgeSubmission(BaseModel):
    document: KnowledgeDocumentDetail
    job: KnowledgeJobRead | None = None


class KnowledgeChunkRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: str
    ordinal: int
    text: str
    tokens: int


class KnowledgeChunkList(BaseModel):
    document_id: str
    items: list[KnowledgeChunkRead]
    total: int


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    agent_id: str | None = Field(default=None, max_length=64)
    top_k: int = Field(default=5, ge=1, le=20)


class KnowledgeSearchHit(BaseModel):
    chunk_id: int
    document_id: str
    document_name: str
    ordinal: int
    text: str
    score: float


class KnowledgeSearchResponse(BaseModel):
    query: str
    results: list[KnowledgeSearchHit]
    took_ms: float
    knowledge_index_version_id: str | None = None


class KnowledgeStats(BaseModel):
    documents: int
    chunks: int
    tokens: int
    indexed: int
    processing: int
    failed: int


class KnowledgeIndexVersionRead(BaseModel):
    id: str
    status: Literal["building", "ready", "failed"]
    active: bool = False
    provider: str
    model: str
    model_revision: str
    dimensions: int
    endpoint: str = ""
    artifact: str = ""
    artifact_revision: str = ""
    artifact_sha256: str = ""
    query_prefix: str = ""
    passage_prefix: str = ""
    normalize: bool = True
    pooling: str = "none"
    chunking: dict[str, Any] = Field(default_factory=dict)
    document_count: int = 0
    chunk_count: int = 0
    token_count: int = 0
    failure_reason: str = ""
    created_by: str = ""
    created_at: datetime
    ready_at: datetime | None = None
    failed_at: datetime | None = None
    updated_at: datetime


class KnowledgeIndexList(BaseModel):
    active_version_id: str | None = None
    active_version_stale: bool = False
    building_job_id: str | None = None
    rebuild_requested: bool = False
    versions: list[KnowledgeIndexVersionRead]


class KnowledgeIndexBuildRequest(BaseModel):
    reason: str = Field(default="manual", max_length=64)


class KnowledgeIndexBuildResponse(BaseModel):
    version: KnowledgeIndexVersionRead
    job_id: str
    job_status: KnowledgeJobStatus
    created: bool


class KnowledgeIndexJobRead(BaseModel):
    id: str
    version_id: str
    status: KnowledgeJobStatus
    attempts: int
    created_at: datetime
    finished_at: datetime | None


ToolKind = Literal["webhook", "system"]
ToolMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE", "-"]
ToolStatus = Literal["ready", "error", "disabled"]
ToolAuthType = Literal["none", "bearer", "api_key", "basic"]
ToolCallStatus = Literal["success", "error"]

BUILTIN_TOOL_NAMES = ("transfer_to_human", "end_call", "detect_voicemail")
TOOL_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"


def default_tool_schema() -> dict[str, Any]:
    return {"type": "object", "properties": {}}


class ToolCreate(BaseModel):
    name: str = Field(pattern=TOOL_NAME_PATTERN, max_length=64)
    kind: ToolKind = "webhook"
    method: ToolMethod = "POST"
    endpoint: str = Field(default="", max_length=2000)
    description: str = Field(default="", max_length=2000)
    parameters: dict[str, Any] = Field(default_factory=default_tool_schema)
    headers: dict[str, str] = Field(default_factory=dict, max_length=20)
    auth_type: ToolAuthType = "none"
    auth_header_name: str = Field(default="", max_length=120)
    auth_username: str = Field(default="", max_length=120)
    auth_secret: str = Field(default="", max_length=4096)
    timeout_seconds: float = Field(default=10, ge=1, le=60)
    max_retries: int = Field(default=0, ge=0, le=5)
    status: ToolStatus = "ready"
    agent_ids: list[str] = Field(default_factory=list, max_length=32)


class ToolUpdate(BaseModel):
    name: str | None = Field(default=None, pattern=TOOL_NAME_PATTERN, max_length=64)
    kind: ToolKind | None = None
    method: ToolMethod | None = None
    endpoint: str | None = Field(default=None, max_length=2000)
    description: str | None = Field(default=None, max_length=2000)
    parameters: dict[str, Any] | None = None
    headers: dict[str, str] | None = Field(default=None, max_length=20)
    auth_type: ToolAuthType | None = None
    auth_header_name: str | None = Field(default=None, max_length=120)
    auth_username: str | None = Field(default=None, max_length=120)
    auth_secret: str | None = Field(default=None, max_length=4096)
    timeout_seconds: float | None = Field(default=None, ge=1, le=60)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    status: ToolStatus | None = None
    agent_ids: list[str] | None = Field(default=None, max_length=32)


class ToolAssignRequest(BaseModel):
    agent_ids: list[str] = Field(default_factory=list, max_length=32)


class ToolRead(BaseModel):
    id: str
    name: str
    kind: ToolKind
    method: ToolMethod
    endpoint: str
    description: str
    parameters: dict[str, Any]
    headers: dict[str, str]
    auth_type: ToolAuthType
    auth_header_name: str
    auth_username: str
    has_auth: bool
    timeout_seconds: float
    max_retries: int
    status: ToolStatus
    agent_ids: list[str]
    agent_names: list[str]
    usage_count: int
    error_count: int
    last_called_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ToolList(BaseModel):
    items: list[ToolRead]
    total: int
    limit: int
    offset: int


class ToolTestRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    agent_id: str | None = Field(default=None, max_length=64)
    conversation_id: str | None = Field(default=None, max_length=64)


class ToolCallRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tool_id: str
    tool_name: str
    agent_id: str | None
    conversation_id: str | None
    status: ToolCallStatus
    status_code: int | None
    attempts: int
    latency_ms: float
    request_method: str
    request_url: str
    arguments: dict[str, Any]
    response_body: str
    response_json: Any | None
    error: str
    created_at: datetime


class ToolCallList(BaseModel):
    items: list[ToolCallRead]
    total: int
    limit: int
    offset: int


class ToolStats(BaseModel):
    tools: int
    webhooks: int
    system: int
    calls: int
    successes: int
    errors: int
    success_rate: float
    avg_latency_ms: float
    last_24h_calls: int


RuntimeSessionStatus = Literal["active", "ended"]
RuntimeProvider = Literal["openai-compatible"]


class RuntimeSessionCreate(BaseModel):
    agent_id: str = Field(max_length=64)
    release_id: str | None = Field(default=None, max_length=64)
    channel: Channel = "Web"
    user_name: str = Field(default="Anonymous", max_length=120)
    user_email: str = Field(default="", max_length=200)
    preview: bool = False


class RuntimeMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class RuntimeEndRequest(BaseModel):
    outcome: str | None = Field(default=None, max_length=40)


class RuntimeSessionSummary(BaseModel):
    id: str
    release_id: str | None = None
    agent_id: str
    agent_name: str
    conversation_id: str
    channel: Channel
    status: RuntimeSessionStatus
    preview: bool
    user_name: str
    user_email: str
    turn_count: int
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None


class RuntimeSessionRead(RuntimeSessionSummary):
    transcript: list[TranscriptItem]
    workflow_state: dict[str, Any] = Field(default_factory=dict)


class RuntimeSessionList(BaseModel):
    items: list[RuntimeSessionSummary]
    total: int
    limit: int
    offset: int


class RuntimeToolEvent(BaseModel):
    call_id: int
    tool_id: str
    name: str
    status: Literal["success", "error"]
    latency_ms: float
    result: Any | None = None
    error: str = ""


class RuntimeGuardrailEvent(BaseModel):
    guardrail_id: str
    name: str
    kind: str
    action: str
    direction: Literal["input", "output"]
    detail: str


class RuntimeReply(BaseModel):
    session_id: str
    message: TranscriptItem
    citations: list[KnowledgeSearchHit]
    tool_calls: list[RuntimeToolEvent]
    guardrails: list[RuntimeGuardrailEvent] = Field(default_factory=list)
    provider: RuntimeProvider
    provider_error: str | None
    # A completed interactive preview sent this model ID in the request. The
    # vendor's serving model may be an alias, so this is not a vendor assertion.
    preview_requested_model: str | None = Field(
        default=None, max_length=100, exclude_if=lambda value: value is None
    )
    took_ms: float
    session_status: RuntimeSessionStatus
    workflow_state: dict[str, Any] = Field(default_factory=dict)


class RuntimeStatus(BaseModel):
    engine: str
    llm_provider: str
    llm_model: str | None
    llm_configured: bool
    pipecat_available: bool
    media_transport: str
    audio_available: bool = False
    audio_transport: str | None = None
    stt_provider: str = "unavailable"
    tts_provider: str = "unavailable"
    active_sessions: int
    total_sessions: int
    license_admitted: bool = True
    license_reason: str = ""
    license_message: str = ""


PhoneProvider = Literal["Twilio", "Telnyx", "SIP trunk"]
PhoneNumberStatus = Literal["active", "paused", "provisioning"]
CallDirection = Literal["inbound", "outbound"]
CallStatus = Literal["in_progress", "completed", "missed", "voicemail", "failed"]
CarrierMode = Literal["live", "byok", "unconfigured"]

PHONE_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
DEFAULT_CONSENT_MESSAGE = "This call may be recorded for quality and training purposes."


class PhoneNumberCreate(BaseModel):
    id: str | None = Field(default=None, pattern=PHONE_ID_PATTERN, max_length=64)
    number: str = Field(min_length=3, max_length=40)
    label: str = Field(min_length=1, max_length=120)
    provider: PhoneProvider = "Twilio"
    region: str = Field(default="United States", max_length=80)
    agent_id: str | None = Field(default=None, max_length=64)
    status: PhoneNumberStatus = "provisioning"
    monthly_cost: float | None = Field(default=None, ge=0, le=10000)
    sip_uri: str = Field(default="", max_length=255)
    sip_username: str = Field(default="", max_length=120)
    sip_secret: str = Field(default="", max_length=4096)
    recording_enabled: bool = True
    consent_message: str = Field(default=DEFAULT_CONSENT_MESSAGE, max_length=500)
    carrier_config: dict[str, Any] = Field(default_factory=dict)


class PhoneNumberUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=120)
    provider: PhoneProvider | None = None
    region: str | None = Field(default=None, max_length=80)
    agent_id: str | None = Field(default=None, max_length=64)
    status: PhoneNumberStatus | None = None
    monthly_cost: float | None = Field(default=None, ge=0, le=10000)
    sip_uri: str | None = Field(default=None, max_length=255)
    sip_username: str | None = Field(default=None, max_length=120)
    sip_secret: str | None = Field(default=None, max_length=4096)
    recording_enabled: bool | None = None
    consent_message: str | None = Field(default=None, max_length=500)
    carrier_config: dict[str, Any] | None = None


class PhoneNumberAssignRequest(BaseModel):
    agent_id: str | None = Field(default=None, max_length=64)


class PhoneNumberRead(BaseModel):
    id: str
    number: str
    label: str
    provider: PhoneProvider
    region: str
    agent_id: str | None
    agent_name: str | None
    status: PhoneNumberStatus
    inbound: int
    monthly_cost: float
    sip_uri: str
    sip_username: str
    has_sip_secret: bool
    recording_enabled: bool
    consent_message: str
    carrier_config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class PhoneNumberList(BaseModel):
    items: list[PhoneNumberRead]
    total: int
    limit: int
    offset: int


class CallCreate(BaseModel):
    phone_number_id: str = Field(max_length=64)
    direction: CallDirection = "inbound"
    from_number: str = Field(default="", max_length=40)
    to_number: str = Field(default="", max_length=40)
    status: CallStatus = "completed"
    outcome: str = Field(default="Completed", max_length=40)
    sentiment: Sentiment = "neutral"
    duration_sec: int = Field(default=0, ge=0, le=86400)
    cost: float = Field(default=0, ge=0)
    summary: str = Field(default="", max_length=4000)
    recording_url: str = Field(default="", max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)
    provider_call_id: str = Field(default="", max_length=120)
    started_at: datetime | None = None
    ended_at: datetime | None = None


class CallTransferRead(BaseModel):
    id: str
    status: Literal["pending", "bridged", "no_answer", "busy", "failed", "unknown"]
    callback_received: bool
    requested_at: datetime
    updated_at: datetime | None = None


class TwilioVoiceStartupRead(BaseModel):
    state: Literal["unobserved", "not_answered", "answered", "agent_ready"]
    carrier_answered_at: datetime | None
    carrier_unanswered_at: datetime | None
    voice_agent_ready_at: datetime | None


class CallRead(BaseModel):
    id: str
    phone_number_id: str
    phone_number: str
    agent_id: str | None
    agent_name: str | None
    direction: CallDirection
    from_number: str
    to_number: str
    status: CallStatus
    outcome: str
    sentiment: Sentiment
    duration_sec: int
    cost: float
    summary: str
    recording_url: str
    conversation_id: str | None
    provider_call_id: str = ""
    carrier_request_state: str = "none"
    voice_startup: TwilioVoiceStartupRead | None = None
    transfer: CallTransferRead | None = None
    started_at: datetime
    ended_at: datetime | None
    created_at: datetime


class CallList(BaseModel):
    items: list[CallRead]
    total: int
    limit: int
    offset: int


RecordingConsentAction = Literal[
    "disclosure_played",
    "grant",
    "deny",
    "withdraw",
    "prior_consent",
]


class RecordingConsentRequest(BaseModel):
    action: RecordingConsentAction
    method: Literal["workspace_api", "agent_attestation"] = "workspace_api"
    idempotency_key: str = Field(default="", max_length=128)
    note: str = Field(default="", max_length=500)
    disclosure_attested: bool = False


class RecordingConsentEventRead(BaseModel):
    event_type: str
    method: str
    actor_type: str
    occurred_at: datetime
    note: str = ""


class RecordingPolicyRead(BaseModel):
    enabled: bool
    mode: str
    status: str
    blocked_reason: str
    disclosure_text: str
    disclosure_required: bool
    consent_required: bool
    consent_methods: list[str]
    disclosure_played_at: datetime | None
    consent_granted_at: datetime | None
    consent_withdrawn_at: datetime | None
    capture_started_at: datetime | None


class CallRecordingRead(BaseModel):
    id: str
    status: str
    channels: str
    format: str
    duration_sec: int
    size_bytes: int
    requested_at: datetime
    available_at: datetime | None
    expires_at: datetime | None
    deleted_at: datetime | None
    failure_reason: str
    deletion_status: str
    can_play: bool
    can_download: bool
    can_export: bool
    can_delete: bool


class CallRecordingState(BaseModel):
    call_id: str
    policy: RecordingPolicyRead
    recording: CallRecordingRead | None
    consent_events: list[RecordingConsentEventRead] = Field(default_factory=list)
    legacy_recording_url: str = ""


class RecordingStartResponse(BaseModel):
    status: str
    recording: CallRecordingRead | None = None


class RecordingDeleteResponse(BaseModel):
    status: str
    recording_id: str


class TestCallRequest(BaseModel):
    to_number: str = Field(min_length=3, max_length=40)


class CallTransferRequest(BaseModel):
    to_number: str | None = Field(default=None, min_length=3, max_length=40)
    fallback_message: str | None = Field(default=None, max_length=500)


class CampaignDialRequest(BaseModel):
    to_number: str = Field(min_length=3, max_length=40)


class TelephonyStats(BaseModel):
    numbers: int
    active: int
    paused: int
    provisioning: int
    inbound_7d: int
    outbound_7d: int
    calls_logged: int
    connect_rate: float
    avg_duration_sec: float
    total_cost: float


class TelephonyCarrier(BaseModel):
    provider: PhoneProvider
    mode: CarrierMode
    connected: bool
    numbers: int
    detail: str


class TelephonyCarrierList(BaseModel):
    items: list[TelephonyCarrier]


TestType = Literal["scenario", "tool", "guardrail"]
TestStatus = Literal["passed", "failed", "not_run"]
TestRunStatus = Literal["passed", "failed", "error"]

TEST_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class ExpectedToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] | None = None
    status: Literal["success", "error"] = "success"


class TurnExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: int = Field(ge=0, le=11)
    text_contains: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(
        default_factory=list, max_length=10
    )
    tools: list[ExpectedToolCall] = Field(default_factory=list, max_length=8)
    max_latency_ms: int | None = Field(default=None, ge=1, le=300000)


class TestRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Literal["draft", "published"] = "draft"
    release_id: str | None = Field(default=None, max_length=64)
    max_duration_seconds: int = Field(default=120, ge=1, le=300)


class EvaluationToolFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["success", "error"] = "success"
    result: dict[str, Any] = Field(default_factory=dict)
    error: str = Field(default="", max_length=2000)


class TestCreate(BaseModel):
    id: str | None = Field(default=None, pattern=TEST_ID_PATTERN, max_length=64)
    agent_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    type: TestType = "scenario"
    scenario: list[str] = Field(min_length=1, max_length=12)
    success_criteria: list[str] = Field(default_factory=list, max_length=20)
    forbidden_phrases: list[str] = Field(default_factory=list, max_length=20)
    expected_tools: list[str] = Field(default_factory=list, max_length=10)
    enabled: bool = True
    turn_expectations: list[TurnExpectation] = Field(default_factory=list, max_length=24)
    tool_fixtures: dict[str, EvaluationToolFixture] = Field(default_factory=dict, max_length=20)


class TestUpdate(BaseModel):
    turn_expectations: list[TurnExpectation] | None = Field(default=None, max_length=24)
    tool_fixtures: dict[str, EvaluationToolFixture] | None = Field(default=None, max_length=20)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    type: TestType | None = None
    scenario: list[str] | None = Field(default=None, min_length=1, max_length=12)
    success_criteria: list[str] | None = Field(default=None, max_length=20)
    forbidden_phrases: list[str] | None = Field(default=None, max_length=20)
    expected_tools: list[str] | None = Field(default=None, max_length=10)
    enabled: bool | None = None


class TestCheck(BaseModel):
    label: str
    passed: bool
    detail: str


class TestTranscriptTurn(BaseModel):
    role: Literal["agent", "user", "tool"]
    text: str


class TestRead(BaseModel):
    id: str
    agent_id: str
    agent_name: str | None
    name: str
    description: str
    type: TestType
    status: TestStatus
    pass_rate: float
    runs: int
    last_run_at: datetime | None
    scenario: list[str]
    success_criteria: list[str]
    forbidden_phrases: list[str]
    expected_tools: list[str]
    enabled: bool
    turn_expectations: list[TurnExpectation] = Field(default_factory=list)
    tool_fixtures: dict[str, EvaluationToolFixture] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class TestList(BaseModel):
    items: list[TestRead]
    total: int
    limit: int
    offset: int


class TestRunRead(BaseModel):
    id: str
    runtime_session_id: str | None = None
    release_id: str | None = None
    configuration_digest: str = ""
    target: str = "legacy"
    tool_mode: str = "legacy"
    turn_events: list[dict[str, Any]] = Field(default_factory=list)
    test_id: str
    test_name: str
    agent_id: str
    agent_name: str | None
    status: TestRunStatus
    score: float
    turns: int
    latency_ms: float
    checks: list[TestCheck]
    transcript: list[TestTranscriptTurn]
    error: str
    started_at: datetime
    completed_at: datetime
    created_at: datetime


class TestRunList(BaseModel):
    items: list[TestRunRead]
    total: int
    limit: int
    offset: int


class BatchRunRequest(TestRunRequest):
    agent_id: str | None = Field(default=None, max_length=64)
    type: TestType | None = None
    only_failing: bool = True


class BatchRunResult(BaseModel):
    skipped: int = 0
    runs: list[TestRunRead]
    total: int
    passed: int
    failed: int
    took_ms: float


class TestStats(BaseModel):
    suite: int
    passing: int
    failing: int
    not_run: int
    runs_7d: int
    avg_pass_rate: float
    avg_latency_ms: float


ChannelKind = Literal["web", "phone", "whatsapp", "sms", "slack", "email", "telegram", "teams"]
ChannelDeploymentStatus = Literal["live", "setup", "paused"]

CHANNEL_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class ChannelCreate(BaseModel):
    id: str | None = Field(default=None, pattern=CHANNEL_ID_PATTERN, max_length=64)
    kind: ChannelKind
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    status: ChannelDeploymentStatus = "setup"
    agent_id: str | None = Field(default=None, max_length=64)
    greeting: str = Field(default="", max_length=2000)
    allowed_domains: list[str] = Field(default_factory=list, max_length=32)
    config: dict[str, Any] = Field(default_factory=dict)


class ChannelUpdate(BaseModel):
    kind: ChannelKind | None = None
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    status: ChannelDeploymentStatus | None = None
    agent_id: str | None = Field(default=None, max_length=64)
    greeting: str | None = Field(default=None, max_length=2000)
    allowed_domains: list[str] | None = Field(default=None, max_length=32)
    config: dict[str, Any] | None = None


class ChannelRead(BaseModel):
    id: str
    kind: ChannelKind
    name: str
    description: str
    status: ChannelDeploymentStatus
    agent_id: str | None
    agent_name: str | None
    conversations_24h: int
    first_response_ms: int
    live_since: datetime | None
    uptime: float
    error_rate: float
    greeting: str
    allowed_domains: list[str]
    config: dict[str, Any]
    last_event_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ChannelList(BaseModel):
    items: list[ChannelRead]
    total: int
    limit: int
    offset: int


class PublicChannelRead(BaseModel):
    id: str
    name: str
    greeting: str
    status: ChannelDeploymentStatus
    agent_id: str
    agent_name: str


class PublicSessionCreate(BaseModel):
    user_name: str = Field(default="Website visitor", max_length=120)
    user_email: str = Field(default="", max_length=200)


class PublicSessionRead(BaseModel):
    session_id: str
    greeting: str
    status: RuntimeSessionStatus
    transcript: list[TranscriptItem]


class ChannelStats(BaseModel):
    total: int
    live: int
    setup: int
    paused: int
    conversations_24h: int
    avg_first_response_ms: float


CampaignStatus = Literal["draft", "scheduled", "running", "paused", "completed"]

CAMPAIGN_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
DEFAULT_RETRY_DELAYS = [240, 1440, 4320]


class CampaignCreate(BaseModel):
    id: str | None = Field(default=None, pattern=CAMPAIGN_ID_PATTERN, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    agent_id: str = Field(min_length=1, max_length=64)
    status: CampaignStatus = "draft"
    contacts: int = Field(default=0, ge=0)
    start_date: datetime | None = None
    calling_window_start: int = Field(default=9, ge=0, le=23)
    calling_window_end: int = Field(default=20, ge=0, le=23)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_delays_minutes: list[int] = Field(
        default_factory=lambda: list(DEFAULT_RETRY_DELAYS), max_length=6
    )
    consent_confirmed: bool = False
    consent_source: str = Field(default="", max_length=80)


class CampaignUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    agent_id: str | None = Field(default=None, max_length=64)
    status: CampaignStatus | None = None
    contacts: int | None = Field(default=None, ge=0)
    start_date: datetime | None = None
    calling_window_start: int | None = Field(default=None, ge=0, le=23)
    calling_window_end: int | None = Field(default=None, ge=0, le=23)
    max_attempts: int | None = Field(default=None, ge=1, le=10)
    retry_delays_minutes: list[int] | None = Field(default=None, max_length=6)
    consent_confirmed: bool | None = None
    consent_source: str | None = Field(default=None, max_length=80)


class CampaignRead(BaseModel):
    id: str
    name: str
    agent_id: str
    agent_name: str | None
    status: CampaignStatus
    contacts: int
    completed: int
    connected: int
    connect_rate: float
    meetings_booked: int
    start_date: datetime | None
    calling_window_start: int
    calling_window_end: int
    max_attempts: int
    retry_delays_minutes: list[int]
    consent_confirmed: bool
    consent_source: str = ""
    consent_confirmed_at: datetime | None = None
    consent_confirmed_by: str = ""
    consent_withdrawn_at: datetime | None = None
    pause_reason: str = ""
    paused_at: datetime | None = None
    dnc_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CampaignList(BaseModel):
    items: list[CampaignRead]
    total: int
    limit: int
    offset: int


class CampaignStats(BaseModel):
    total: int
    active: int
    scheduled: int
    paused: int
    draft: int
    completed: int
    contacts: int
    reached: int
    avg_connect_rate: float
    meetings_booked: int
    dnc_entries: int
    workspace_timezone: str


class CampaignCallRead(BaseModel):
    id: str
    phone_number: str
    agent_id: str | None
    agent_name: str | None
    to_number: str
    status: CallStatus
    outcome: str
    sentiment: Sentiment
    duration_sec: int
    cost: float
    provider_call_id: str = ""
    started_at: datetime


class CampaignCallList(BaseModel):
    items: list[CampaignCallRead]
    total: int


class CampaignDialResult(BaseModel):
    campaign: CampaignRead
    call: CampaignCallRead


class CampaignContactCreate(BaseModel):
    phone: str = Field(min_length=3, max_length=40)
    name: str = Field(default="", max_length=120)


class CampaignContactBulkCreate(BaseModel):
    contacts: list[CampaignContactCreate] = Field(min_length=1, max_length=5000)


class CampaignContactRead(BaseModel):
    id: int
    campaign_id: str
    phone: str
    name: str
    status: str
    attempts: int
    last_attempt_at: datetime | None
    last_call_id: str | None
    last_outcome: str = ""
    next_attempt_at: datetime | None = None
    consent_confirmed: bool | None = None
    consent_source: str = ""
    consent_confirmed_at: datetime | None = None
    consent_confirmed_by: str = ""
    consent_note: str = ""
    consent_withdrawn_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CampaignContactList(BaseModel):
    items: list[CampaignContactRead]
    total: int
    limit: int
    offset: int


class CampaignContactImportResult(BaseModel):
    imported: int
    skipped: int
    invalid: int
    dnc: int
    total: int


class CampaignRunRequest(BaseModel):
    limit: int = Field(default=5, ge=1, le=25)


class CampaignRunResult(BaseModel):
    campaign: CampaignRead
    dialed: int
    skipped: int
    failed: int
    errors: list[str]
    calls: list[CampaignCallRead]


class CampaignDispatchAccepted(BaseModel):
    """202 response for a durably recorded campaign action."""

    run_id: str
    campaign_id: str
    action: str
    status: str
    enqueued: int
    skipped: int
    job_ids: list[str]
    skip_reasons: dict[str, int] = Field(default_factory=dict)
    contact_id: int | None = None
    duplicate: bool = False
    replayed: bool = False
    campaign: CampaignRead


class CampaignDispatchProgress(BaseModel):
    queued: int = 0
    claimed: int = 0
    dialing: int = 0
    accepted: int = 0
    ambiguous: int = 0
    blocked: int = 0
    terminal: int = 0
    cancelled: int = 0
    attempts: dict[str, int] = Field(default_factory=dict)
    next_eligible_at: datetime | None = None
    last_error: str = ""
    pause_reason: str = ""


class CampaignDispatchJobRead(BaseModel):
    id: str
    contact_id: int | None
    kind: str
    status: str
    attempt_count: int
    eligible_at: datetime
    dispatched_at: datetime | None
    pause_reason: str
    last_error: str
    updated_at: datetime


class CampaignAttemptRead(BaseModel):
    id: int
    campaign_id: str
    contact_id: int
    phone: str
    name: str
    attempt_number: int
    status: str
    outcome: str
    error: str
    provider_call_id: str
    call_id: str | None
    call_status: str | None = None
    carrier_request_state: str | None = None
    dialed_at: datetime | None
    accepted_at: datetime | None
    ended_at: datetime | None
    reconciled_at: datetime | None
    reconciled_by: str


class CampaignDispatchStatus(BaseModel):
    campaign_id: str
    progress: CampaignDispatchProgress
    jobs: list[CampaignDispatchJobRead]
    attempts: list[CampaignAttemptRead]


class CampaignAttemptReconcile(BaseModel):
    resolution: Literal["no_call", "call_placed", "cancelled"]
    provider_call_id: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=2000)


class CampaignContactConsentUpdate(BaseModel):
    consent_confirmed: bool
    consent_source: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=500)


class DncEntryCreate(BaseModel):
    phone: str = Field(min_length=3, max_length=40)
    reason: str = Field(default="Requested removal", max_length=120)
    source: str = Field(default="Manual", max_length=80)


class DncEntryRead(BaseModel):
    id: int
    phone: str
    reason: str
    source: str
    created_at: datetime


class DncEntryList(BaseModel):
    items: list[DncEntryRead]
    total: int
    limit: int
    offset: int


AnalyticsMetricKind = Literal["count", "currency", "seconds", "percent", "rating"]


class AnalyticsStat(BaseModel):
    key: str
    label: str
    value: float
    kind: AnalyticsMetricKind
    delta: float
    positive: bool
    history: list[float] = Field(default_factory=list)


class AnalyticsPoint(BaseModel):
    date: str
    label: str
    conversations: int
    calls: int
    cost: float
    llm_cost: float
    avg_duration_sec: float
    success_rate: float
    csat: float


class AnalyticsOutcome(BaseModel):
    label: str
    value: int


class AnalyticsSentiment(BaseModel):
    positive: float
    neutral: float
    negative: float


class AnalyticsTopic(BaseModel):
    label: str
    count: int
    change: int


class AnalyticsEvaluation(BaseModel):
    id: str
    user_name: str
    agent_id: str
    agent_name: str
    outcome: str
    sentiment: Sentiment
    summary: str
    score: float
    started_at: datetime


class AnalyticsCostSlice(BaseModel):
    label: str
    value: float
    amount: float


class AnalyticsLatency(BaseModel):
    stt_ms: float
    llm_ms: float
    tts_ms: float
    total_ms: float
    available: bool = False


class AnalyticsSummary(BaseModel):
    conversations: int
    conversations_change: float
    success_rate: float
    success_change: float
    avg_duration_sec: float
    duration_change: float
    total_cost: float
    cost_change: float
    avg_cost: float
    avg_cost_change: float
    llm_cost: float
    llm_cost_change: float
    avg_llm_cost: float
    avg_llm_cost_change: float
    csat: float
    csat_change: float
    calls: int
    connected_calls: int
    connect_rate: float
    calls_cost: float
    active_conversations: int
    live_agents: int
    tests: int
    test_pass_rate: float
    tools: int
    tool_error_rate: float
    channels: int
    channel_conversations_24h: int
    campaigns_active: int
    campaign_reached: int
    campaign_meetings: int


class AnalyticsAgentRead(BaseModel):
    id: str
    name: str
    initials: str
    color: str
    status: str
    conversations: int
    success_rate: float
    avg_duration_sec: float
    total_cost: float
    avg_cost: float
    llm_cost: float
    csat: float
    sentiment: AnalyticsSentiment
    trend: list[int] = Field(default_factory=list)


class WorkspaceAnalytics(BaseModel):
    days: int
    generated_at: datetime
    summary: AnalyticsSummary
    series: list[AnalyticsPoint]
    stats: list[AnalyticsStat]
    by_agent: list[AnalyticsAgentRead]
    outcomes: list[AnalyticsOutcome]
    sentiment: AnalyticsSentiment
    topics: list[AnalyticsTopic]
    evaluations: list[AnalyticsEvaluation]


class AgentAnalytics(BaseModel):
    days: int
    generated_at: datetime
    agent_id: str
    agent_name: str
    status: str
    summary: AnalyticsSummary
    series: list[AnalyticsPoint]
    stats: list[AnalyticsStat]
    outcomes: list[AnalyticsOutcome]
    sentiment: AnalyticsSentiment
    topics: list[AnalyticsTopic]
    evaluations: list[AnalyticsEvaluation]
    cost_breakdown: list[AnalyticsCostSlice]
    latency: AnalyticsLatency


WebhookStatus = Literal["active", "paused"]
WebhookHealth = Literal["healthy", "failing"]
WebhookDeliveryStatus = Literal["success", "failed"]


class WebhookEndpointCreate(BaseModel):
    id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$", max_length=64)
    url: str = Field(min_length=8, max_length=2048)
    description: str = Field(default="", max_length=500)
    events: list[str] = Field(min_length=1, max_length=32)
    status: WebhookStatus = "active"
    max_retries: int = Field(default=2, ge=0, le=5)


class WebhookEndpointUpdate(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    description: str | None = Field(default=None, max_length=500)
    events: list[str] | None = Field(default=None, min_length=1, max_length=32)
    status: WebhookStatus | None = None
    max_retries: int | None = Field(default=None, ge=0, le=5)


class WebhookEndpointRead(BaseModel):
    id: str
    url: str
    description: str
    events: list[str]
    status: WebhookStatus
    health: WebhookHealth
    max_retries: int
    failure_count: int
    deliveries_7d: int
    success_rate: float
    last_delivery_at: datetime | None
    last_error: str
    created_at: datetime
    updated_at: datetime


class WebhookEndpointList(BaseModel):
    items: list[WebhookEndpointRead]
    total: int


class WebhookDeliveryRead(BaseModel):
    id: int | str
    endpoint_id: str
    event: str
    event_id: str | None = None
    status: Literal["success", "failed", "queued", "running", "blocked", "cancelled"]
    status_code: int | None
    attempts: int
    latency_ms: float
    response_body: str
    error: str
    created_at: datetime


class WebhookDeliveryAttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    attempt_number: int
    status: Literal["running", "succeeded", "failed", "retried", "abandoned"]
    outcome: str
    status_code: int | None
    retryable: bool
    latency_ms: float
    created_at: datetime
    updated_at: datetime


class WebhookDeliveryAttemptList(BaseModel):
    items: list[WebhookDeliveryAttemptRead]
    total: int
    limit: int
    offset: int


class WebhookDeliveryList(BaseModel):
    items: list[WebhookDeliveryRead]
    total: int
    limit: int
    offset: int


class WebhookStats(BaseModel):
    endpoints: int
    active: int
    paused: int
    failing: int
    deliveries_7d: int
    success_rate: float
    last_delivery_at: datetime | None


class WebhookEventInfo(BaseModel):
    id: str
    label: str
    description: str


class WebhookSigningSecret(BaseModel):
    secret: str


class WebhookTestResult(BaseModel):
    endpoint_id: str
    delivery: WebhookDeliveryRead


class AuthUserRead(BaseModel):
    id: str
    email: str
    name: str
    avatar_color: str


class AuthWorkspaceRead(BaseModel):
    id: str
    name: str
    slug: str
    plan: str
    role: str


class AuthSessionRead(BaseModel):
    user: AuthUserRead
    workspace: AuthWorkspaceRead
    role: str
    workspaces: list[AuthWorkspaceRead]
    auth_mode: Literal["session", "api_key"] = "session"
    key_type: Literal["session", "role", "scoped"] = "session"
    scopes: list[str] = Field(default_factory=list)
    token: str | None = None


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=12, max_length=200)
    name: str = Field(min_length=1, max_length=120)
    workspace_name: str = Field(min_length=1, max_length=120)


class InviteAcceptRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=12, max_length=200)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=12, max_length=200)


class PasswordForgotRequest(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class PasswordResetRequest(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: str = Field(min_length=12, max_length=200)


class WorkspaceSettingsRead(BaseModel):
    id: str
    name: str
    slug: str
    plan: str
    region: str
    timezone: str
    retention_days: int
    logo_url: str
    billing_email: str


class WorkspaceSettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    region: str | None = Field(default=None, max_length=32)
    timezone: str | None = Field(default=None, max_length=64)
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    logo_url: str | None = Field(default=None, max_length=2000)
    billing_email: str | None = Field(default=None, max_length=200)


class SwitchWorkspaceRequest(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=64)


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class WorkspaceMemberRead(BaseModel):
    id: str
    user_id: str
    name: str
    email: str
    role: str
    avatar_color: str
    created_at: datetime


class WorkspaceMemberCreate(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    name: str = Field(default="", max_length=120)
    role: Literal["viewer", "member", "admin"] = "member"


class WorkspaceMemberUpdate(BaseModel):
    role: Literal["viewer", "member", "admin", "owner"]


class ApiKeyRead(BaseModel):
    id: str
    name: str
    prefix: str
    role: str
    key_type: Literal["role", "scoped"] = "role"
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeyCreated(ApiKeyRead):
    secret: str


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # An explicit role without key_type retains the legacy request behavior.
    key_type: Literal["role", "scoped"] = "scoped"
    role: Literal["admin", "member", "viewer"] = "admin"
    preset: str | None = "agent-builder"
    scopes: list[str] | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ApiKeyScopeRead(BaseModel):
    name: str
    description: str
    group: str
    in_preset: bool


class ApiKeyPresetRead(BaseModel):
    id: str
    name: str
    description: str
    scopes: list[str]
    ttl_days: int | None


class ApiKeyCatalog(BaseModel):
    presets: list[ApiKeyPresetRead]
    scopes: list[ApiKeyScopeRead]
    default_preset: str


class InvitationRead(BaseModel):
    id: str
    email: str
    role: str
    expires_at: datetime
    accepted_at: datetime | None
    created_at: datetime


class MemberInviteResult(BaseModel):
    member: WorkspaceMemberRead | None = None
    invitation: InvitationRead | None = None
    invite_url: str | None = None


GuardrailKind = Literal["blocklist", "topic", "pii", "length", "custom"]
GuardrailAction = Literal["block", "warn", "redact"]


class GuardrailCreate(BaseModel):
    agent_id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=120)
    kind: GuardrailKind = "blocklist"
    action: GuardrailAction = "block"
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class GuardrailUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    kind: GuardrailKind | None = None
    action: GuardrailAction | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None


class GuardrailRead(BaseModel):
    id: str
    agent_id: str
    name: str
    kind: str
    action: str
    config: dict[str, Any]
    enabled: bool
    created_at: datetime
    updated_at: datetime


class GuardrailList(BaseModel):
    items: list[GuardrailRead]
    total: int


class ProcedureCreate(BaseModel):
    agent_id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=4000)
    trigger: str = Field(default="", max_length=240)
    steps: list[str] = Field(default_factory=list, max_length=50)
    position: int = Field(default=0, ge=0)
    enabled: bool = True


class ProcedureUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=4000)
    trigger: str | None = Field(default=None, max_length=240)
    steps: list[str] | None = Field(default=None, max_length=50)
    position: int | None = Field(default=None, ge=0)
    enabled: bool | None = None


class ProcedureRead(BaseModel):
    id: str
    agent_id: str
    name: str
    description: str
    trigger: str
    steps: list[str]
    position: int
    enabled: bool
    created_at: datetime
    updated_at: datetime


class ProcedureList(BaseModel):
    items: list[ProcedureRead]
    total: int


class AgentVersionRead(BaseModel):
    id: str
    agent_id: str
    version: int
    label: str
    snapshot: dict[str, Any]
    created_by: str
    created_at: datetime


class AgentVersionCreate(BaseModel):
    label: str = Field(default="", max_length=120)


class AgentVersionList(BaseModel):
    items: list[AgentVersionRead]
    total: int


class WorkflowValidationIssueRead(BaseModel):
    severity: Literal["error", "warning"]
    code: str
    message: str
    node_id: str | None = None
    edge_id: str | None = None


class AgentWorkflowRead(BaseModel):
    id: str
    agent_id: str
    schema_version: int = 1
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    validation_issues: list[WorkflowValidationIssueRead] = Field(default_factory=list)
    updated_by: str
    updated_at: datetime


class AgentWorkflowUpdate(BaseModel):
    schema_version: Literal[2] = 2
    nodes: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    edges: list[dict[str, Any]] = Field(default_factory=list, max_length=1000)


class EndUserCreate(BaseModel):
    name: str = Field(default="Anonymous", max_length=120)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=40)
    tags: list[str] = Field(default_factory=list, max_length=20)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EndUserUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=40)
    tags: list[str] | None = Field(default=None, max_length=20)
    metadata: dict[str, Any] | None = None


class EndUserRead(BaseModel):
    id: str
    name: str
    email: str
    phone: str
    tags: list[str]
    metadata: dict[str, Any]
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime


class EndUserList(BaseModel):
    items: list[EndUserRead]
    total: int


IssueSeverity = Literal["low", "medium", "high", "critical"]
IssueStatus = Literal["open", "investigating", "resolved", "ignored"]


class IssueCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=8000)
    agent_id: str | None = Field(default=None, max_length=64)
    conversation_id: str | None = Field(default=None, max_length=64)
    severity: IssueSeverity = "medium"
    assignee: str = Field(default="", max_length=120)


class IssueUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=8000)
    severity: IssueSeverity | None = None
    status: IssueStatus | None = None
    assignee: str | None = Field(default=None, max_length=120)


class IssueRead(BaseModel):
    id: str
    title: str
    description: str
    agent_id: str | None
    conversation_id: str | None
    severity: str
    status: str
    assignee: str
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class IssueList(BaseModel):
    items: list[IssueRead]
    total: int
    limit: int
    offset: int


class IssueStats(BaseModel):
    total: int
    open: int
    investigating: int
    resolved: int
    ignored: int
    critical: int
    high: int


class VoiceRead(BaseModel):
    id: str
    name: str
    provider: str
    language: str
    gender: str
    description: str


class VoiceList(BaseModel):
    items: list[VoiceRead]
    total: int


class IntegrationCreate(BaseModel):
    provider: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    config: dict[str, Any] = Field(default_factory=dict)
    credentials: dict[str, str] = Field(default_factory=dict)


class IntegrationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    config: dict[str, Any] | None = None
    credentials: dict[str, str] | None = None
    status: Literal["connected", "disconnected", "error"] | None = None


class IntegrationReadiness(BaseModel):
    """Local prerequisites only. A ready integration has not necessarily passed a provider check."""

    ready: bool
    reason: str | None = None


class IntegrationRead(BaseModel):
    id: str
    provider: str
    name: str
    status: str
    config: dict[str, Any]
    has_credentials: bool
    readiness: IntegrationReadiness
    last_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class IntegrationList(BaseModel):
    items: list[IntegrationRead]
    total: int


class IntegrationTestResult(BaseModel):
    integration: IntegrationRead
    ok: bool
    detail: str
