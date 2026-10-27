from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ONEONE_", env_file=".env", extra="ignore")

    app_name: str = "OneOne Labs API"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./oneone.db"
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    seed_demo_data: bool = True
    allow_private_webhooks: bool = True

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 30
    llm_max_tokens: int = 500

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    telnyx_api_key: str = ""
    telephony_webhook_base_url: str = ""

    audio_enabled: bool = True
    audio_sample_rate: int = 16000
    stt_model_path: str = "models/ggml-tiny.en.bin"
    stt_language: str = "en"
    tts_voice: str = "slt"
    vad_threshold: float = 0.02
    vad_silence_ms: int = 700
    vad_min_speech_ms: int = 250
    vad_max_utterance_ms: int = 20000

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)


@lru_cache
def get_settings() -> Settings:
    return Settings()
