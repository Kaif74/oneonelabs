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


@lru_cache
def get_settings() -> Settings:
    return Settings()
