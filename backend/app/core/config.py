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

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)


@lru_cache
def get_settings() -> Settings:
    return Settings()
