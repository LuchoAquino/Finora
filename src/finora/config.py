"""Configuración de Finora, leída de variables de entorno o del archivo `.env`.

Todo secreto (tokens, claves, URL de la base de datos) vive aquí y en ningún otro
sitio del código. Los campos son opcionales para que el proyecto arranque aunque
falte alguna cuenta todavía: cada parte del código comprueba lo que necesita.

FINORA_ENV_FILE dice qué archivo leer (por defecto, `.env`): con `secrets/prod.env`, las migraciones
se aplican a la base de producción. En Render no hay archivo, solo variables de entorno.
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

    # Base de datos: Postgres local (docker compose) en desarrollo, Neon en producción.
    # Formato SQLAlchemy con el driver psycopg 3, que sirve tanto en modo síncrono como asíncrono.
    database_url: str = "postgresql+psycopg://finora:finora@localhost:5434/finora"

    # Telegram: el token que da @BotFather.
    telegram_bot_token: SecretStr | None = None
    # Ids de Telegram que pueden usar el bot, separados por comas. Vacío = cualquiera.
    # Así nadie más gasta mi cuota de Groq. En producción es obligatorio.
    allowed_user_ids: str = ""

    # LLM: Groq (principal) y Gemini (respaldo). Nombres "proveedor/modelo" (ver finora.llm_client).
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    llm_text_model: str = "groq/openai/gpt-oss-20b"
    llm_fallback_model: str = "gemini/gemini-flash-lite-latest"  # respaldo de texto y visión
    llm_vision_model: str = "groq/qwen/qwen3.8-27b"  # el único de Groq que lee imágenes
    llm_audio_model: str = "groq/whisper-large-v3-turbo"
    llm_audio_fallback_model: str = "groq/whisper-large-v3"  # otra cuota diaria en Groq

    # Mis nombres tal como salen en los estados de cuenta, separados por comas (p. ej.
    # "Perez Gomez, Juan Perez"). Una transferencia a/de esos nombres es entre mis cuentas
    # (⭐ "Abono -> Tarjeta"). Vive en .env y no en el código: es un dato personal.
    own_names: str = ""

    # Moneda y zona horaria por defecto ("hoy" y "ayer" dependen de dónde estoy).
    default_currency: str = "EUR"
    timezone: str = "Europe/Paris"

    # Google Sheets: la cuenta de servicio, como archivo JSON (en mi PC) o ese mismo JSON en base64
    # (en Render, donde solo hay variables de entorno). Y un Sheet de prueba compartido con ella.
    google_service_account_file: Path = Path("secrets/google-service-account.json")
    google_service_account_base64: SecretStr | None = None
    google_test_sheet_url: str | None = None

    # Modo webhook (producción). Las dos las pone Render: la URL pública del servicio y el puerto.
    render_external_url: str | None = None
    port: int = 8080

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
