from functools import lru_cache

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ONEONE_", env_file=".env", extra="ignore")

    app_name: str = "OneOne Labs API"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    # Optional identity supplied by the release pipeline; reported by diagnostics.
    build_version: str = ""
    build_commit: str = ""
    database_url: str = "sqlite:///./oneone.db"
    frontend_url: str = "http://localhost:3000"
    cors_origins: list[str] = []
    allowed_hosts: list[str] = ["*"]
    log_level: str = "INFO"
    metrics_token: str = ""

    # OpenTelemetry export. An empty ``otel_endpoint`` disables export entirely,
    # so telemetry stays off unless an operator opts in. ``otel_auth_token`` is
    # sent only as an authorization header and is never logged.
    otel_endpoint: str = ""
    otel_service_name: str = ""
    otel_auth_token: str = ""
    otel_traces_sampler: str = "parentbased_always_on"
    otel_export_timeout_seconds: float = 5
    otel_trace_schedule_delay_ms: int = 5000
    otel_metric_interval_seconds: int = 30
    otel_console_export: bool = False
    voice_playback_summary_sample_rate: float = 1.0

    # Bootstrap: creates the first owner when the users table is empty.
    bootstrap_email: str = ""
    bootstrap_password: str = ""
    bootstrap_workspace_name: str = "Workspace"
    session_ttl_days: int = 14
    cookie_secure: bool | None = None
    cookie_domain: str = ""
    invite_ttl_hours: int = 72
    password_reset_ttl_minutes: int = 60

    # Transactional email for invitations and password resets.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    smtp_ssl: bool = False

    # Integration credentials are encrypted at rest with a key derived from this.
    secret_key: str = ""

    auto_create_tables: bool = True
    allow_private_webhooks: bool = False
    knowledge_max_upload_bytes: int = 10_000_000
    knowledge_fetch_max_bytes: int = 5_000_000
    knowledge_fetch_timeout_seconds: float = 15
    knowledge_storage_dir: str = "knowledge-storage"
    knowledge_job_max_attempts: int = Field(default=3, ge=1, le=10)
    knowledge_job_lease_seconds: int = Field(default=300, ge=30, le=3600)
    knowledge_job_retry_backoff_seconds: int = 15
    knowledge_job_retention_days: int = 30
    knowledge_dispatch_grace_seconds: int = 30
    knowledge_recovery_interval_seconds: int = 30

    # Private call recording. Capture is configured on by default at the
    # workspace level, but media is only requested after the per-call policy's
    # disclosure/consent evidence is satisfied. Filesystem storage lives inside
    # the knowledge storage tree by default so the existing backup archive
    # covers captured media. The S3 backend is private-only and uses the
    # instance/task role or the standard AWS credential chain; no bucket keys
    # belong in browser contracts or logs.
    recording_storage_backend: str = "filesystem"
    recording_storage_dir: str = ""
    recording_s3_bucket: str = ""
    recording_s3_prefix: str = "oneone-recordings"
    recording_s3_region: str = ""
    recording_s3_endpoint_url: str = ""
    recording_s3_force_path_style: bool = False
    recording_max_bytes: int = Field(default=200_000_000, ge=1_000_000, le=2_000_000_000)
    recording_download_timeout_seconds: float = Field(default=60, ge=5, le=300)
    recording_download_redirects: int = Field(default=2, ge=0, le=5)
    recording_job_max_attempts: int = Field(default=5, ge=1, le=20)
    recording_job_lease_seconds: int = Field(default=300, ge=30, le=3600)
    recording_job_retry_backoff_seconds: int = Field(default=30, ge=5, le=600)
    recording_recovery_interval_seconds: int = Field(default=30, ge=5, le=300)
    recording_retention_sweep_limit: int = Field(default=500, ge=1, le=5000)
    recording_tombstone_retention_days: int = Field(default=30, ge=1, le=365)
    recording_max_export_bytes: int = Field(
        default=200_000_000, ge=1_000_000, le=2_000_000_000
    )

    # Workspace data export. Exports stream stable, bounded batches from a single
    # consistent transaction into a temporary artifact under ``export_dir`` and
    # never hold the whole workspace in memory. ``export_batch_size`` caps rows
    # read per round; ``export_concurrency_limit`` bounds simultaneous exports
    # per process; ``export_min_free_bytes`` refuses a start that would run the
    # filesystem out of room; ``export_max_bytes`` aborts an artifact that grows
    # past the cap; and ``export_artifact_ttl_seconds`` ages out artifacts left
    # behind by an interrupted download. An empty ``export_dir`` uses a
    # dedicated subdirectory of the system temp directory.
    export_batch_size: int = Field(default=500, ge=1, le=100_000)
    export_concurrency_limit: int = Field(default=2, ge=1, le=64)
    export_min_free_bytes: int = Field(default=200_000_000, ge=0, le=10_000_000_000_000)
    export_max_bytes: int = Field(default=1_000_000_000, ge=1_000_000, le=10_000_000_000_000)
    export_artifact_ttl_seconds: int = Field(default=3600, ge=60, le=604_800)
    export_dir: str = ""

    # Durable campaign dispatch. Jobs are database rows; Redis only carries the
    # job and workspace identifiers. A lease is short because the carrier call
    # itself is never retried automatically after an ambiguous response.
    campaign_job_lease_seconds: int = Field(default=120, ge=30, le=900)
    campaign_recovery_interval_seconds: int = Field(default=30, ge=5, le=300)
    campaign_dispatch_grace_seconds: int = Field(default=30, ge=5, le=300)
    campaign_request_retention_days: int = Field(default=7, ge=1, le=90)
    campaign_record_retention_days: int = Field(default=365, ge=7, le=3650)
    campaign_capacity_retry_seconds: int = Field(default=15, ge=5, le=300)
    campaign_ambiguous_hold_seconds: int = Field(default=3600, ge=300, le=86400)
    campaign_resume_batch_limit: int = Field(default=25, ge=1, le=500)
    voice_reservation_ttl_seconds: int = Field(default=300, ge=30, le=3600)

    # Durable webhook delivery. Delivery intent lives in PostgreSQL; Redis only
    # carries the job and workspace identifiers. Payloads and response handling
    # are bounded, and a signing secret is never persisted in the job row.
    webhook_delivery_max_attempts: int = Field(default=5, ge=1, le=20)
    webhook_delivery_lease_seconds: int = Field(default=120, ge=30, le=900)
    webhook_delivery_retry_backoff_seconds: int = Field(default=30, ge=5, le=600)
    webhook_delivery_recovery_interval_seconds: int = Field(default=30, ge=5, le=300)
    webhook_delivery_grace_seconds: int = Field(default=30, ge=5, le=300)
    webhook_delivery_timeout_seconds: float = Field(default=5.0, ge=1, le=30)
    webhook_delivery_max_payload_bytes: int = Field(default=64_000, ge=1_000, le=1_000_000)
    webhook_delivery_retention_days: int = Field(default=30, ge=1, le=365)

    login_max_attempts: int = 8
    login_window_seconds: int = 300
    redis_url: str = ""
    # Public provider hosts allowed for BYOK LLM connections (plus the Deepgram
    # speech host, which is independently pinned by the speech adapter). Every
    # host must still resolve to a public address and be reached over HTTPS/443.
    # Operators can tighten or extend this with ONEONE_PROVIDER_ALLOWED_HOSTS.
    provider_allowed_hosts: list[str] = [
        "api.openai.com",
        "api.anthropic.com",
        "api.groq.com",
        "api.together.xyz",
        "api.mistral.ai",
        "api.deepseek.com",
        "api.fireworks.ai",
        "api.perplexity.ai",
        "api.x.ai",
        "openrouter.ai",
        "api.cerebras.ai",
        "api.sambanova.ai",
        "api.novita.ai",
        "api.hyperbolic.xyz",
        "api.moonshot.cn",
        "api.cohere.com",
        "generativelanguage.googleapis.com",
        "api.deepgram.com",
    ]
    # Self-hosted/dev escape hatch: accept any public HTTPS provider host instead
    # of requiring an allowlist entry. The host must still resolve to a public
    # address and be reached over HTTPS/443, which keeps SSRF protections in
    # place. Keep this false for managed deployments.
    provider_allow_any_host: bool = False
    allow_installation_llm: bool = False
    allow_unpublished_agents: bool = False
    # Absolute lifetime of a runtime session, applied to every continuation path
    # (HTTP/voice turns, public messages, ticket issuance, socket admission and
    # workers). Reconnects retain the original deadline; a session admitted while
    # licensed may continue past entitlement expiry only within this bound.
    runtime_session_max_seconds: int = Field(default=900, ge=60, le=86400)

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 30
    llm_max_tokens: int = 500

    # Embedding providers: "" auto-detects, or local | endpoint | lexical.
    embedding_provider: str = ""
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_model_revision: str = ""
    embedding_dimensions: int = 768
    embedding_timeout_seconds: float = 20
    embedding_local_model_path: str = ""
    embedding_local_model_file: str = "model_quantized.onnx"
    embedding_local_tokenizer_file: str = "tokenizer.json"
    embedding_artifact: str = ""
    embedding_artifact_revision: str = ""
    embedding_artifact_sha256: str = ""
    embedding_tokenizer_sha256: str = ""
    embedding_query_prefix: str = ""
    embedding_passage_prefix: str = ""
    embedding_batch_size: int = Field(default=16, ge=1, le=128)
    embedding_max_tokens: int = Field(default=512, ge=8, le=512)
    embedding_threads: int = Field(default=0, ge=0, le=64)
    embedding_local_timeout_seconds: float = Field(default=120, ge=1, le=3600)
    embedding_verify_artifacts: bool = True
    embedding_warmup: bool = True
    knowledge_index_retention_days: int = Field(default=30, ge=1, le=3650)
    knowledge_index_build_max_attempts: int = Field(default=3, ge=1, le=10)
    knowledge_index_build_lease_seconds: int = Field(default=900, ge=60, le=7200)
    # Upper bound on chunk rows materialized for a single search. Candidate
    # selection pushes the workspace/version/document and lexical filters into
    # storage and only full content for this many chunks is loaded before
    # ranking. A larger value trades memory and latency for recall on lexical
    # queries whose match set exceeds the bound.
    knowledge_search_candidate_limit: int = Field(default=400, ge=1, le=100_000)

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    telnyx_api_key: str = ""
    telnyx_public_key: str = ""
    telephony_webhook_base_url: str = ""
    telephony_public_base_url: str = ""
    telephony_voice_url: str = ""
    telephony_media_token: str = ""
    telephony_unavailable_message: str = (
        "This number is not available right now. Please try again later."
    )
    # Legacy compatibility only. Existing installation-level Twilio credentials
    # may be imported into a workspace-owned, verified connection. Keep false
    # unless an operator is deliberately migrating an older installation.
    allow_installation_twilio: bool = False
    # The legacy Twilio Media Streams bridge is not the production carrier
    # audio path. It is disabled unless explicitly enabled with a shared token.
    telephony_legacy_media_enabled: bool = False
    twilio_request_timeout_seconds: float = Field(default=10, ge=1, le=60)
    # Production carrier media. The stream URL is derived from
    # ONEONE_TELEPHONY_PUBLIC_BASE_URL unless explicitly overridden.
    telephony_media_url: str = ""
    telephony_media_token_ttl_seconds: int = Field(default=120, ge=15, le=900)
    # End a carrier call after this many seconds without inbound audio or active
    # playback. Configurable silence prompts require the worker TTS prompt API
    # and are documented as a follow-up; zero disables the monitor.
    telephony_silence_timeout_seconds: int = Field(default=30, ge=0, le=600)
    telephony_dtmf_enabled: bool = True

    # Customer-side license verification. Remote calls are disabled when the
    # service URL is empty; local verification keeps working during outages.
    license_service_url: str = ""
    license_public_keys: dict[str, str] = {}
    license_public_keys_file: str = ""
    license_required_release: str = "oneone-1"
    license_clock_tolerance_seconds: int = Field(default=300, ge=0, le=3600)
    license_http_timeout_seconds: float = Field(default=10, ge=1, le=60)
    license_dev_mode: bool = False
    license_admin_emails: list[str] = []
    # One-time first-owner setup codes. A replacement invalidates the
    # outstanding code for the same account.
    installation_setup_code_ttl_minutes: int = Field(default=60, ge=5, le=10080)

    audio_enabled: bool = True
    allow_local_audio: bool = False
    audio_sample_rate: int = 16000
    stt_model_path: str = "models/ggml-tiny.en.bin"
    stt_language: str = "en"
    tts_voice: str = "slt"
    vad_threshold: float = 0.02
    voice_endpointing_ms: int = Field(default=300, ge=100, le=1000)
    vad_silence_ms: int = 700
    vad_min_speech_ms: int = 250
    vad_max_utterance_ms: int = 20000

    # Local Silero VAD accelerates end-of-speech detection for the Deepgram
    # preview/voice path. When active, Deepgram's own endpointing is kept as a
    # slower fallback; without the model the fallback values are used directly.
    silero_vad_enabled: bool = True
    silero_vad_model_path: str = ""
    silero_vad_threshold: float = Field(default=0.5, ge=0.1, le=0.9)
    silero_vad_min_speech_ms: int = Field(default=200, ge=50, le=1000)
    silero_vad_min_silence_ms: int = Field(default=350, ge=100, le=1500)
    deepgram_endpointing_ms: int = Field(default=1000, ge=100, le=5000)
    deepgram_utterance_end_ms: int = Field(default=1500, ge=200, le=5000)
    deepgram_fallback_endpointing_ms: int = Field(default=300, ge=100, le=5000)
    deepgram_fallback_utterance_end_ms: int = Field(default=1000, ge=200, le=5000)

    # Dedicated voice workers. The worker boundary is disabled by default so
    # existing single-process preview and local-audio development keep working.
    voice_worker_enabled: bool = False
    voice_worker_secret: str = ""
    voice_worker_id: str = ""
    voice_worker_advertise_url: str = ""
    voice_worker_max_sessions: int = Field(default=2, ge=1, le=100)
    voice_workspace_max_sessions: int = Field(default=2, ge=1, le=100)
    voice_installation_max_sessions: int = Field(default=10, ge=1, le=1000)
    voice_ownership_lease_seconds: int = Field(default=20, ge=5, le=300)
    voice_worker_heartbeat_seconds: int = Field(default=5, ge=1, le=60)
    voice_worker_drain_seconds: int = Field(default=30, ge=0, le=600)
    voice_worker_connect_timeout_seconds: float = Field(default=5, ge=0.5, le=60)
    voice_worker_idle_timeout_seconds: int = Field(default=900, ge=30, le=3600)
    voice_worker_frame_bytes: int = Field(default=32_000, ge=320, le=32_000)
    voice_worker_queue_size: int = Field(default=32, ge=2, le=256)
    voice_turn_queue_size: int = Field(default=2, ge=1, le=16)
    voice_worker_retries: int = Field(default=2, ge=0, le=5)
    voice_reaper_interval_seconds: int = Field(default=30, ge=5, le=300)

    @model_validator(mode="after")
    def _voice_lease_timing(self):
        if self.voice_worker_heartbeat_seconds * 3 >= self.voice_ownership_lease_seconds:
            raise ValueError("Voice ownership lease must exceed three heartbeat intervals")
        return self

    @model_validator(mode="after")
    def _legacy_media_requires_token(self):
        if self.telephony_legacy_media_enabled and not self.telephony_media_token.strip():
            raise ValueError(
                "ONEONE_TELEPHONY_LEGACY_MEDIA_ENABLED requires "
                "ONEONE_TELEPHONY_MEDIA_TOKEN"
            )
        return self

    @model_validator(mode="after")
    def _license_dev_mode_not_production(self):
        if self.is_production and self.license_dev_mode:
            raise ValueError("ONEONE_LICENSE_DEV_MODE is not allowed in production")
        if self.is_production and self.license_service_url.startswith("http://"):
            raise ValueError(
                "ONEONE_LICENSE_SERVICE_URL must use https in production"
            )
        return self

    @field_validator("license_service_url")
    @classmethod
    def _normalize_license_service_url(cls, value: str) -> str:
        url = (value or "").strip().rstrip("/")
        if url and not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("ONEONE_LICENSE_SERVICE_URL must be an http(s) URL")
        return url

    @field_validator("license_required_release")
    @classmethod
    def _validate_license_release(cls, value: str) -> str:
        release = (value or "").strip()
        if not release:
            raise ValueError("ONEONE_LICENSE_REQUIRED_RELEASE must not be empty")
        return release

    @field_validator("license_admin_emails")
    @classmethod
    def _normalize_license_admin_emails(cls, value: list[str]) -> list[str]:
        return sorted({email.strip().lower() for email in (value or []) if email and email.strip()})

    @field_validator("provider_allowed_hosts")
    @classmethod
    def _normalize_provider_allowed_hosts(cls, value: list[str]) -> list[str]:
        return [host.lower() for host in value]

    @field_validator("environment")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("recording_storage_backend")
    @classmethod
    def _normalize_recording_backend(cls, value: str) -> str:
        backend = (value or "filesystem").strip().lower()
        if backend not in {"filesystem", "s3"}:
            raise ValueError("ONEONE_RECORDING_STORAGE_BACKEND must be filesystem or s3")
        return backend

    @field_validator("recording_s3_prefix")
    @classmethod
    def _normalize_recording_prefix(cls, value: str) -> str:
        return (value or "").strip().strip("/")

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def recording_storage_path(self):
        from pathlib import Path

        if self.recording_storage_dir.strip():
            return Path(self.recording_storage_dir).expanduser()
        # Keep the default inside the archived knowledge tree so a filesystem
        # backup captures both source material and call media.
        return Path(self.knowledge_storage_dir).expanduser() / "recordings"

    @property
    def recording_configured(self) -> bool:
        if self.recording_storage_backend == "s3":
            return bool(self.recording_s3_bucket.strip())
        return True

    @property
    def cors_origin_list(self) -> list[str]:
        if self.cors_origins:
            return [origin.rstrip("/") for origin in self.cors_origins]
        return [self.frontend_url.rstrip("/")]

    @property
    def secure_cookies(self) -> bool:
        return self.cookie_secure if self.cookie_secure is not None else self.is_production

    @property
    def bootstrap_configured(self) -> bool:
        return bool(self.bootstrap_email.strip() and self.bootstrap_password)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)

    @property
    def embedding_configured(self) -> bool:
        provider = self.embedding_provider.strip().lower()
        if provider == "lexical":
            return False
        if provider == "local":
            return bool(self.embedding_local_model_path)
        if provider == "endpoint":
            return bool(self.embedding_base_url and self.embedding_model)
        return bool(
            self.embedding_local_model_path
            or (self.embedding_base_url and self.embedding_model)
        )

    @property
    def email_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    @property
    def twilio_configured(self) -> bool:
        return bool(self.twilio_account_sid and self.twilio_auth_token)

    @property
    def telephony_canonical_base_url(self) -> str:
        """The exact public base Twilio uses for signed callbacks.

        ``ONEONE_TELEPHONY_PUBLIC_BASE_URL`` is authoritative. The older
        ``ONEONE_TELEPHONY_WEBHOOK_BASE_URL`` remains a compatibility alias.
        Forwarded headers are never trusted for signature reconstruction.
        """
        return (
            self.telephony_public_base_url.strip()
            or self.telephony_webhook_base_url.strip()
        ).rstrip("/")

    @property
    def telnyx_configured(self) -> bool:
        return bool(self.telnyx_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
