"""Camino LLM: texto libre → lista de movimientos.

Se usa solo cuando finora.parsing.quick_parse no entiende el mensaje con seguridad.
- **Salida estructurada:** el modelo debe responder un JSON que cumpla el esquema `Extraction`
  (Pydantic). Si no lo cumple, se rechaza: nunca se guarda texto libre del modelo.
- **Listas cerradas:** el modelo solo puede elegir medios de pago y categorías de MIS listas;
  si inventa un nombre, se descarta (queda vacío y el bot pregunta).
- **Respaldo:** si Groq falla (cuota agotada, caída), se reintenta con Gemini.

LiteLLM da la misma interfaz para Groq, Gemini, OpenAI…: cambiar de proveedor es cambiar
el nombre del modelo en .env (LLM_TEXT_MODEL), sin tocar código.
"""

import datetime as dt
import json
import logging
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from finora.config import Settings
from finora.parsing import Draft

log = logging.getLogger(__name__)


class ExtractedMovement(BaseModel):
    description: str = Field(description="Nombre corto y limpio del gasto o ingreso, p. ej. 'Uber' o 'Almuerzo'")
    amount: float = Field(gt=0, description="Monto positivo, sin signo")
    kind: Literal["expense", "income", "transfer"]
    currency: Literal["EUR", "PEN", "USD"] | None = None
    date: dt.date | None = Field(None, description="Fecha ISO (AAAA-MM-DD); null si no se menciona")
    payment_method: str | None = Field(None, description="Medio de pago (en transferencias: el de origen)")
    to_payment_method: str | None = Field(None, description="Solo transferencias: medio de destino")
    category: str | None = None


class Extraction(BaseModel):
    movements: list[ExtractedMovement]


class LLMUnavailable(Exception):
    """Ni Groq ni Gemini respondieron (cuota agotada o caídos)."""


SYSTEM_PROMPT = """Eres el extractor de movimientos de un bot de finanzas personales.
El usuario escribe en español (a veces mezclado con francés o inglés) lo que gastó o recibió.
Devuelve SOLO un JSON con la lista de movimientos que menciona.

Reglas:
- kind: "expense" si pagó algo, "income" si recibió dinero, "transfer" si movió dinero entre
  SUS PROPIOS medios de pago (p. ej. "pasé 10 de BNP a N26").
- amount siempre positivo. Si un mensaje tiene varios gastos, devuelve un movimiento por gasto.
- payment_method y to_payment_method: usa EXACTAMENTE un nombre de esta lista, o null:
  {methods}
- category: usa EXACTAMENTE un nombre de esta lista, o null si dudas:
  {categories}
- currency: EUR, PEN (soles) o USD (dólares). null si no se menciona.
- date: hoy es {today} ({weekday}). Resuelve "ayer", "el lunes", etc. null si no se menciona.
- description: corta y limpia, con mayúscula inicial ("Uber", "Café", "Cena con amigos").
- Si el mensaje no describe ningún movimiento de dinero, devuelve {{"movements": []}}.
"""

WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _api_key(settings: Settings, model: str) -> str | None:
    secret = settings.groq_api_key if model.startswith("groq/") else settings.gemini_api_key
    return secret.get_secret_value() if secret else None


async def _ask(model: str, messages: list[dict], settings: Settings) -> Extraction:
    # Import diferido: LiteLLM tarda varios segundos en cargarse, y así el bot arranca rápido
    # y solo lo paga la primera vez que un mensaje necesita el LLM.
    import litellm

    litellm.suppress_debug_info = True
    response = await litellm.acompletion(
        model=model,
        messages=messages,
        response_format=Extraction,  # LiteLLM lo convierte en "json_schema" para el proveedor
        api_key=_api_key(settings, model),
        temperature=0,
        timeout=30,
    )
    return Extraction.model_validate_json(response.choices[0].message.content)


async def extract(
    text: str,
    methods: dict[str, str],
    categories: list[str],
    today: dt.date,
    settings: Settings,
) -> list[Draft]:
    """Pide al LLM los movimientos del mensaje y los convierte en borradores validados."""
    prompt = SYSTEM_PROMPT.format(
        methods=json.dumps(list(methods), ensure_ascii=False),
        categories=json.dumps(categories, ensure_ascii=False),
        today=today.isoformat(),
        weekday=WEEKDAYS[today.weekday()],
    )
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": text}]

    extraction = None
    for model in (settings.llm_text_model, settings.llm_fallback_model):
        try:
            extraction = await _ask(model, messages, settings)
            break
        except Exception as e:  # cuota, red, JSON inválido (ValidationError)…: probar el siguiente
            log.warning("LLM %s falló: %s: %s", model, type(e).__name__, str(e)[:200])
    if extraction is None:
        raise LLMUnavailable

    drafts = []
    for m in extraction.movements:
        method = m.payment_method if m.payment_method in methods else None
        to_method = m.to_payment_method if m.to_payment_method in methods else None
        kind = m.kind if (m.kind != "transfer" or (method and to_method and method != to_method)) else "expense"
        # Como en mi Notion: las transferencias se describen "Origen → Destino".
        description = f"{method} → {to_method}" if kind == "transfer" else m.description.strip()[:120]
        drafts.append(
            Draft(
                description=description or "Sin descripción",
                amount=Decimal(str(m.amount)).quantize(Decimal("0.01")),
                currency=m.currency or (methods[method] if method else settings.default_currency),
                currency_explicit=m.currency is not None,
                date=m.date if m.date and abs((m.date - today).days) <= 366 else today,
                kind=kind,
                payment_method=method,
                to_payment_method=to_method if kind == "transfer" else None,
                category_guess=m.category if m.category in categories else None,
                raw_text=text,
            )
        )
    return drafts
