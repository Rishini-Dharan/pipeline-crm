from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./pipeline.db"
    jwt_secret: str = "dev-only-change-me"
    access_token_minutes: int = 30
    refresh_token_days: int = 14
    # M2 job worker. Off by default (tests/manual runs use POST /follow-ups/run-due);
    # the Docker image sets JOBS_ENABLED=true for deployed environments.
    jobs_enabled: bool = False
    jobs_poll_seconds: float = 5.0
    jobs_batch_size: int = 10
    retry_base_seconds: float = 30.0
    jobs_visibility_seconds: int = 600


@lru_cache
def get_settings() -> Settings:
    return Settings()
