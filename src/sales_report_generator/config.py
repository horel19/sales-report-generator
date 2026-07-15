"""Application configuration loaded from environment variables and a local ``.env`` file.

Values are typed and validated at load time with ``pydantic-settings``. Secrets
(the SMTP password and the GenAI API key) are stored as ``pydantic.SecretStr`` so
they are not accidentally exposed through logs or ``repr`` output.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the sales report generator.

    Required values — the SMTP credentials and the report recipient — have no
    sensible default and must be supplied via the environment or ``.env``. The
    optional Google Sheets and GenAI integrations default to ``None`` so the app
    degrades gracefully when they are left blank.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- SMTP / email delivery ---
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str
    smtp_password: SecretStr

    # --- Recipient ---
    report_recipient: str

    # --- Report schedule (weekly APScheduler cron) ---
    # day is an APScheduler day-of-week token (mon, tue, ...); hour is 0-23.
    report_schedule_day: str = "mon"
    report_schedule_hour: int = 8

    # --- Data source (CSV by default) ---
    sales_data_path: Path = Path("data/sample_sales.csv")

    # --- Optional integrations ---
    google_sheets_credentials_path: Path | None = None
    google_genai_api_key: SecretStr | None = None

    @field_validator(
        "google_sheets_credentials_path",
        "google_genai_api_key",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        """Treat empty ``.env`` entries as unset so optional features stay off."""
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance loaded from the environment.

    Cached so repeated calls reuse a single instance; clear the cache
    (``get_settings.cache_clear()``) to reload after changing env vars.
    """
    return Settings()
