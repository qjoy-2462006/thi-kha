"""Application configuration loaded from environment variables / .env."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Database
    database_url: str = "postgresql+asyncpg://thikha:change-me-local@db:5432/thikha"

    # Server
    backend_port: int = 8000
    cors_origins: str = "http://localhost:3000"

    # Translation defaults
    max_upload_mb: int = 100
    provider_timeout_seconds: int = 60
    provider_max_retries: int = 3

    # PDF storage root (uploads/ + translated/ subdirectories, PRD §6)
    pdf_dir: str = "data/pdfs"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
