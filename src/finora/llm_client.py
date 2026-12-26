"""Cliente mínimo para Groq y Gemini.

Los dos proveedores ofrecen una API **compatible con OpenAI**: la misma forma de pedir un chat
o una transcripción, solo cambia la URL y la clave. Bastan unas líneas sobre `httpx`, y se evita
una librería como LiteLLM, que ocupaba ~240 MB de memoria (en Render hay 512 MB en total).

Los nombres de modelo tienen el formato "proveedor/modelo":
    "groq/openai/gpt-oss-20b"         → Groq,   modelo "openai/gpt-oss-20b"
    "gemini/gemini-flash-lite-latest" → Gemini, modelo "gemini-flash-lite-latest"
"""

import copy

import httpx
from pydantic import BaseModel

from finora.config import Settings

PROVIDERS = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}


class LLMError(Exception):
    """El proveedor respondió con un error (clave inválida, modelo caído, petición rechazada…)."""


class RateLimitError(LLMError):
    """HTTP 429: se acabó la cuota por minuto o por día. El mensaje dice cuánto esperar."""


def _provider(model: str, settings: Settings) -> tuple[str, str, str]:
    """ "groq/openai/gpt-oss-20b" → (URL base, "openai/gpt-oss-20b", clave)."""
    provider, _, name = model.partition("/")
    if provider not in PROVIDERS:
        raise LLMError(f"Proveedor desconocido: {provider!r} (se espera groq/… o gemini/…)")
    secret = settings.groq_api_key if provider == "groq" else settings.gemini_api_key
    if not secret:
        raise LLMError(f"Falta la clave de {provider} en .env")
    return PROVIDERS[provider], name, secret.get_secret_value()


def strict_schema(schema: type[BaseModel]) -> dict:
    """El esquema JSON de un modelo Pydantic en "modo estricto".

    El modo estricto pide que cada objeto liste TODAS sus propiedades en `required` y no acepte
    otras (`additionalProperties: false`). Los campos opcionales siguen pudiendo ser `null`.
    """
    result = copy.deepcopy(schema.model_json_schema())

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if "default" in node and node["default"] is None:
                del node["default"]  # en modo estricto todo es "required": un default null sobra
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(result)
    return result


def _raise_for_error(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    try:
        body = response.json()
        message = (body[0] if isinstance(body, list) else body)["error"]["message"]
    except Exception:
        message = response.text
    error = RateLimitError if response.status_code == 429 else LLMError
    raise error(f"HTTP {response.status_code}: {message[:500]}")


async def chat_json(
    model: str, messages: list[dict], schema: type[BaseModel], settings: Settings, timeout: float
) -> str:
    """Un chat que DEBE responder un JSON con la forma de `schema`. Devuelve el texto del JSON."""
    base, name, key = _provider(model, settings)
    payload = {
        "model": name,
        "messages": messages,
        "temperature": 0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "schema": strict_schema(schema), "strict": True},
        },
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            f"{base}/chat/completions", json=payload, headers={"Authorization": f"Bearer {key}"}
        )
    _raise_for_error(response)
    content = response.json()["choices"][0]["message"].get("content")
    if not content:
        raise LLMError("Respuesta vacía del modelo")
    return content


async def transcription(
    model: str, audio: bytes, filename: str, prompt: str, settings: Settings, timeout: float
) -> str:
    """Audio → texto con Whisper (Groq). El audio va en el cuerpo de la petición y no se guarda."""
    base, name, key = _provider(model, settings)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            f"{base}/audio/transcriptions",
            data={"model": name, "prompt": prompt, "response_format": "json"},
            files={"file": (filename, audio)},
            headers={"Authorization": f"Bearer {key}"},
        )
    _raise_for_error(response)
    return response.json()["text"]
