"""Configuración de Finora, leída de variables de entorno o del archivo `.env`.

Todo secreto (tokens, claves, URL de la base de datos) vive aquí y en ningún otro
sitio del código. Los campos son opcionales para que el proyecto arranque aunque
falte alguna cuenta todavía: cada parte del código comprueba lo que necesita.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Base de datos: Postgres local (docker compose) en desarrollo, Neon en producción.
    # Formato SQLAlchemy con el driver psycopg 3, que sirve tanto en modo síncrono como asíncrono.
    database_url: str = "postgresql+psycopg://finora:finora@localhost:5434/finora"

    # Telegram: el token que da @BotFather.
    telegram_bot_token: SecretStr | None = None
    # Ids de Telegram que pueden usar el bot, separados por comas. Vacío = cualquiera.
    # Mientras el bot corre en mi PC, así nadie más gasta mi cuota de Groq.
    allowed_user_ids: str = ""

    # LLM: Groq (principal) y Gemini (respaldo), con los nombres de modelo de LiteLLM.
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    llm_text_model: str = "groq/openai/gpt-oss-20b"
    llm_fallback_model: str = "gemini/gemini-flash-lite-latest"  # respaldo de texto y visión (ver bitácora fase 2)
    llm_vision_model: str = "groq/qwen/qwen3.8-27b"  # el único de Groq que lee imágenes (fase 0)
    llm_audio_model: str = "groq/whisper-large-v3-turbo"
    llm_audio_fallback_model: str = "groq/whisper-large-v3"  # otra cuota diaria en Groq

    # Mis nombres tal como salen en los estados de cuenta, separados por comas (p. ej.
    # "Perez Gomez, Juan Perez"). Una transferencia a/de esos nombres es entre mis cuentas
    # (⭐ "Abono -> Tarjeta"). Vive en .env y no en el código: es un dato personal.
    own_names: str = ""

    # Moneda y zona horaria por defecto ("hoy" y "ayer" dependen de dónde estoy).
    default_currency: str = "EUR"
    timezone: str = "Europe/Paris"

    # Google Sheets: JSON de la cuenta de servicio y un Sheet de prueba compartido con ella.
    google_service_account_file: Path = Path("secrets/google-service-account.json")
    google_test_sheet_url: str | None = None

    @field_validator("database_url")
    @classmethod
    def _use_psycopg3(cls, url: str) -> str:
        """Acepta "postgresql://…" (el formato de Neon) y le indica a SQLAlchemy el driver psycopg 3."""
        for prefix in ("postgresql://", "postgres://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url

    @property
    def psycopg_url(self) -> str:
        """La misma URL en el formato que entiende psycopg directamente (sin "+psycopg")."""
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
