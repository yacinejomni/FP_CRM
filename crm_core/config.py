from functools import lru_cache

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

    # Comma-separated list of allowed frontend origins (Next.js dev server by default).
    cors_origins: str = "http://localhost:3000"

    @property
    def enabled_modules_list(self) -> list[str]:
        return _split_csv(self.enabled_modules)

    @property
    def cors_origins_list(self) -> list[str]:
        return _split_csv(self.cors_origins)

    def check_runtime_safety(self) -> None:
        if self.environment in {"staging", "production"} and self.secret_key == DEFAULT_SECRET:
            raise RuntimeError("SECRET_KEY must be set to a strong random value outside dev.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
