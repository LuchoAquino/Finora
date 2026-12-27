"""A minimal client for Groq and Gemini.

Both providers offer an **OpenAI-compatible** API: the same way to ask for a chat or a transcription,
only the URL and the key change. A few lines on top of `httpx` are enough, and they avoid a library
like LiteLLM, which took ~240 MB of memory (Render gives 512 MB in total).

Model names have the format "provider/model":
    "groq/openai/gpt-oss-20b"         → Groq,   model "openai/gpt-oss-20b"
    "gemini/gemini-flash-lite-latest" → Gemini, model "gemini-flash-lite-latest"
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
    """The provider answered with an error (invalid key, model down, request rejected…)."""


class RateLimitError(LLMError):
    """HTTP 429: the quota per minute or per day ran out. The message says how long to wait."""


def _provider(model: str, settings: Settings) -> tuple[str, str, str]:
    """ "groq/openai/gpt-oss-20b" → (base URL, "openai/gpt-oss-20b", key)."""
    provider, _, name = model.partition("/")
    if provider not in PROVIDERS:
        raise LLMError(f"Unknown provider: {provider!r} (expected groq/… or gemini/…)")
    secret = settings.groq_api_key if provider == "groq" else settings.gemini_api_key
    if not secret:
        raise LLMError(f"The {provider} key is missing in .env")
    return PROVIDERS[provider], name, secret.get_secret_value()


def strict_schema(schema: type[BaseModel]) -> dict:
    """The JSON schema of a Pydantic model in "strict mode".

    Strict mode asks every object to list ALL its properties in `required` and to accept no others
    (`additionalProperties: false`). Optional fields can still be `null`.
    """
    result = copy.deepcopy(schema.model_json_schema())

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if "default" in node and node["default"] is None:
                del node["default"]  # in strict mode everything is "required": a null default is useless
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
    """A chat that MUST answer with a JSON shaped like `schema`. Returns the JSON text."""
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
        raise LLMError("Empty answer from the model")
    return content


async def transcription(
    model: str, audio: bytes, filename: str, prompt: str, settings: Settings, timeout: float
) -> str:
    """Audio → text with Whisper (Groq). The audio goes in the request body and is not stored."""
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
