"""Central settings, loaded from environment / ``.env``.

Uses pydantic-settings so every value is typed and validated once at startup.
Import the singleton via :func:`get_settings`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Storage ---
    db_path: Path = Field(default=Path("data/gst_agent.sqlite3"), alias="GST_AGENT_DB_PATH")
    files_root: Path = Field(default=Path("client_files"), alias="GST_AGENT_FILES_ROOT")
    backup_root: Path = Field(default=Path("backups"), alias="GST_AGENT_BACKUP_ROOT")

    # --- Gmail ---
    gmail_credentials_path: Path = Field(default=Path("credentials.json"), alias="GMAIL_CREDENTIALS_PATH")
    gmail_token_path: Path = Field(default=Path("token.json"), alias="GMAIL_TOKEN_PATH")
    gmail_query: str = Field(default="newer_than:35d has:attachment", alias="GMAIL_QUERY")

    # --- Tally ---
    tally_host: str = Field(default="127.0.0.1", alias="TALLY_HOST")
    tally_port: int = Field(default=9000, alias="TALLY_PORT")

    # --- GSP ---
    gsp_provider: str = Field(default="mock", alias="GSP_PROVIDER")
    gsp_base_url: str = Field(default="", alias="GSP_BASE_URL")
    gsp_api_key: SecretStr = Field(default=SecretStr(""), alias="GSP_API_KEY")
    gsp_client_id: str = Field(default="", alias="GSP_CLIENT_ID")
    gsp_client_secret: SecretStr = Field(default=SecretStr(""), alias="GSP_CLIENT_SECRET")
    gsp_sandbox: bool = Field(default=True, alias="GSP_SANDBOX")

    # --- AI ---
    # Secrets use SecretStr so repr()/logs show '**********' instead of the value;
    # call .get_secret_value() at the point of use.
    anthropic_api_key: SecretStr = Field(default=SecretStr(""), alias="ANTHROPIC_API_KEY")
    ai_classify_model: str = Field(default="claude-haiku-4-5", alias="AI_CLASSIFY_MODEL")
    ai_review_model: str = Field(default="claude-sonnet-5", alias="AI_REVIEW_MODEL")
    client_match_confidence_threshold: float = Field(
        default=0.80, alias="CLIENT_MATCH_CONFIDENCE_THRESHOLD"
    )

    # --- Notifications ---
    notify_channel: str = Field(default="email", alias="NOTIFY_CHANNEL")
    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_user: str = Field(default="", alias="SMTP_USER")
    smtp_password: SecretStr = Field(default=SecretStr(""), alias="SMTP_PASSWORD")
    smtp_from: str = Field(default="", alias="SMTP_FROM")
    notify_to: str = Field(default="", alias="NOTIFY_TO")
    whatsapp_phone_id: str = Field(default="", alias="WHATSAPP_PHONE_ID")
    whatsapp_token: SecretStr = Field(default=SecretStr(""), alias="WHATSAPP_TOKEN")

    @property
    def tally_url(self) -> str:
        return f"http://{self.tally_host}:{self.tally_port}"


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings singleton."""
    return Settings()
