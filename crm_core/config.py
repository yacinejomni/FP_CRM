from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SECRET = "dev-only-insecure-secret-change-me-in-env"


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    """All configuration comes from environment variables (or a .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "CRM Core"
    environment: str = "dev"  # dev | test | staging | production

    database_url: str = "postgresql+psycopg://crm:crm@localhost:5432/crm"

    secret_key: str = DEFAULT_SECRET
    access_token_expire_minutes: int = 60 * 8

    # Comma-separated list of business modules to load from the `modules/` package,
    # e.g. "real_estate". Core modules (iam, contacts, ...) are always loaded.
    enabled_modules: str = ""

    # ISO 4217 code used for deals created without an explicit currency.
    default_currency: str = "EUR"

    # Sync worker (`python -m crm_core.cli sync`): retries wait base * 2^(attempt-1) seconds,
    # capped at the max; a job gives up after sync_max_attempts. A job left "processing"
    # longer than sync_claim_timeout_seconds (worker crash) is claimed again: keep it well
    # above the slowest adapter call.
    sync_max_attempts: int = 8
    sync_retry_base_seconds: int = 30
    sync_retry_max_seconds: int = 3600
    sync_claim_timeout_seconds: int = 600
    sync_poll_seconds: int = 10

    # IANA timezone used for "today" in "my tasks" when the request gives no ?tz=.
    default_timezone: str = "UTC"

    # Attachments: files live in this folder (a Docker volume: back it up WITH the database).
    storage_local_path: str = "/data/attachments"
    attachment_max_bytes: int = 10 * 1024 * 1024
    # Comma-separated file extensions accepted for upload. HTML/SVG/scripts are always refused.
    attachment_allowed_types: str = (
        "pdf,png,jpg,jpeg,gif,webp,heic,heif,txt,csv,doc,docx,xls,xlsx,odt,ods"
    )

    # Comma-separated list of allowed frontend origins (Next.js dev server by default).
    cors_origins: str = "http://localhost:3000"

    @property
    def enabled_modules_list(self) -> list[str]:
        return _split_csv(self.enabled_modules)

    @property
    def attachment_allowed_types_list(self) -> list[str]:
        return [t.lower().lstrip(".") for t in _split_csv(self.attachment_allowed_types)]

    @property
    def cors_origins_list(self) -> list[str]:
        return _split_csv(self.cors_origins)

    def check_runtime_safety(self) -> None:
        if self.environment in {"staging", "production"} and self.secret_key == DEFAULT_SECRET:
            raise RuntimeError("SECRET_KEY must be set to a strong random value outside dev.")


@lru_cache
def get_settings() -> Settings:
    return Settings()


def app_settings(request: Request) -> Settings:
    """Settings of the running app (create_app(settings)): tests pass their own."""
    return request.app.state.settings


AppSettings = Annotated[Settings, Depends(app_settings)]
