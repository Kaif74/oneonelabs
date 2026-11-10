from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ONEONE_", env_file=".env", extra="ignore")

    app_name: str = "OneOne Labs API"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./oneone.db"
    frontend_url: str = "http://localhost:3000"
    cors_origins: list[str] = []
    allowed_hosts: list[str] = ["*"]
    log_level: str = "INFO"
    metrics_token: str = ""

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

    login_max_attempts: int = 8
    login_window_seconds: int = 300
    redis_url: str = ""
    provider_allowed_hosts: list[str] = ["api.openai.com", "api.deepgram.com"]
    allow_installation_llm: bool = False
    allow_unpublished_agents: bool = False

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 30
    llm_max_tokens: int = 500

    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_dimensions: int = 768
    embedding_timeout_seconds: float = 20

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    telnyx_api_key: str = ""
    telnyx_public_key: str = ""
    telephony_webhook_base_url: str = ""
    telephony_voice_url: str = ""
    telephony_media_token: str = ""

    audio_enabled: bool = True
    allow_local_audio: bool = False
    audio_sample_rate: int = 16000
    stt_model_path: str = "models/ggml-tiny.en.bin"
    stt_language: str = "en"
    tts_voice: str = "slt"
    vad_threshold: float = 0.02
    vad_silence_ms: int = 700
    vad_min_speech_ms: int = 250
    vad_max_utterance_ms: int = 20000

    @field_validator("environment")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        return value.strip().lower()

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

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
        return bool(self.embedding_base_url and self.embedding_model)

    @property
    def email_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    @property
    def twilio_configured(self) -> bool:
        return bool(self.twilio_account_sid and self.twilio_auth_token)

    @property
    def telnyx_configured(self) -> bool:
        return bool(self.telnyx_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
