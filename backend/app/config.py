from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example).

    Secret values are never logged or returned by the API.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://app:app@postgres:5432/competitive_analysis"

    # Symmetric key (Fernet, urlsafe base64, 32 bytes) used to encrypt OAuth refresh tokens at rest.
    token_encryption_key: str = Field(..., min_length=40)
    # HMAC key used to sign the OAuth `state` parameter.
    oauth_state_secret: str = Field(..., min_length=32)

    # Backend -> n8n: webhook URL and the shared header secret n8n checks before running.
    n8n_webhook_url: str = "http://n8n:5678/webhook/competitive-analysis"
    n8n_webhook_secret: str = Field(..., min_length=32)
    # n8n -> backend: HMAC key used to sign callbacks.
    n8n_callback_secret: str = Field(..., min_length=32)
    n8n_trigger_timeout_seconds: float = 20.0

    # Google OAuth client (Web application type).
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/oauth/google/callback"

    # An analysis still running after this many seconds is marked failed (watchdog).
    analysis_timeout_seconds: int = 900
    watchdog_interval_seconds: int = 30
    callback_max_skew_seconds: int = 300

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
