"""Finora's settings, read from environment variables or from the `.env` file.

Every secret (tokens, keys, the database URL) lives here and nowhere else in the code. The fields are
optional so that the project starts even if some account is still missing: each part of the code
checks what it needs.

FINORA_ENV_FILE says which file to read (`.env` by default): with `secrets/prod.env`, migrations are
applied to the production database. On Render there is no file, only environment variables.
"""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.environ.get("FINORA_ENV_FILE", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    # Database: local Postgres (docker compose) in development, Neon in production.
    # SQLAlchemy format with the psycopg 3 driver, which works both in sync and async mode.
    database_url: str = "postgresql+psycopg://finora:finora@localhost:5434/finora"

    # Telegram: the token given by @BotFather.
    telegram_bot_token: SecretStr | None = None
    # Telegram ids that can use the bot, separated by commas. Empty = anyone.
    # That way nobody else spends my Groq quota. Required in production.
    allowed_user_ids: str = ""

    # LLM: Groq (main) and Gemini (fallback). Names are "provider/model" (see finora.llm_client).
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    llm_text_model: str = "groq/openai/gpt-oss-20b"
    llm_fallback_model: str = "gemini/gemini-flash-lite-latest"  # fallback for text and vision
    llm_vision_model: str = "groq/qwen/qwen3.8-27b"  # the only one on Groq that reads images
    llm_audio_model: str = "groq/whisper-large-v3-turbo"
    llm_audio_fallback_model: str = "groq/whisper-large-v3"  # a separate daily quota on Groq

    # My names as they appear in the bank statements, separated by commas (e.g. "Perez Gomez,
    # Juan Perez"). A transfer to/from those names is between my own accounts (⭐ "Own transfer").
    # It lives in .env and not in the code: it is personal data.
    own_names: str = ""

    # Default currency and time zone ("today" and "yesterday" depend on where I am).
    default_currency: str = "EUR"
    timezone: str = "Europe/Paris"

    # Google Sheets: the service account, as a JSON file (on my PC) or that same JSON in base64 (on
    # Render, where there are only environment variables). And a test Sheet shared with it.
    google_service_account_file: Path = Path("secrets/google-service-account.json")
    google_service_account_base64: SecretStr | None = None
    google_test_sheet_url: str | None = None

    # Webhook mode (production). Render sets both: the service's public URL and the port.
    render_external_url: str | None = None
    port: int = 8080

    @field_validator("database_url")
    @classmethod
    def _use_psycopg3(cls, url: str) -> str:
        """Accepts "postgresql://…" (Neon's format) and tells SQLAlchemy to use the psycopg 3 driver."""
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url

    @property
    def psycopg_url(self) -> str:
        """The same URL in the format psycopg understands directly (without "+psycopg")."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)

    @property
    def own_name_list(self) -> list[str]:
        return [n.strip() for n in self.own_names.split(",") if n.strip()]

    @property
    def allowed_ids(self) -> set[int]:
        return {int(x) for x in self.allowed_user_ids.replace(" ", "").split(",") if x}


@lru_cache
def get_settings() -> Settings:
    return Settings()
