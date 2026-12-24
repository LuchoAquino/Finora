"""Camino LLM: texto libre, audio o fotos → lista de movimientos.

Se usa cuando finora.parsing.quick_parse no entiende el mensaje con seguridad, y siempre para
audios y fotos.
- **Salida estructurada:** el modelo debe responder un JSON que cumpla un esquema Pydantic
  (`Extraction` o `ImageExtraction`). Si no lo cumple, se rechaza: nunca se guarda texto libre.
- **Listas cerradas:** el modelo solo puede elegir medios de pago y categorías de MIS listas;
  si inventa un nombre, se descarta (queda vacío y el bot pregunta).
- **Respaldo:** si Groq falla (cuota agotada, caída), se reintenta con Gemini (o, en audio,
  con el otro Whisper de Groq, que tiene su propia cuota).

Tres entradas, un mismo final:
    texto ──────────────────────────▶ extract()       ─┐
    audio ──▶ transcribe() (Whisper) ─▶ extract()       ├─▶ _to_draft() ─▶ list[Draft]
    foto  ──▶ extract_image() (modelo con visión) ─────┘

LiteLLM da la misma interfaz para Groq, Gemini, OpenAI…: cambiar de proveedor es cambiar
el nombre del modelo en .env, sin tocar código.
"""

import asyncio
import base64
import datetime as dt
import json
import logging
import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from finora.config import Settings
from finora.parsing import Draft, find_method, normalize

log = logging.getLogger(__name__)


# ── Esquemas que el modelo debe cumplir ─────────────────────────────────────────────────


class ExtractedMovement(BaseModel):
    description: str = Field(description="Nombre corto y limpio del gasto o ingreso, p. ej. 'Uber' o 'Almuerzo'")
    # Sin validar > 0 aquí: si el modelo devuelve una fila en 0 (p. ej. "MANT. CUENTA S/ 0.00"),
    # no debe invalidar TODA la respuesta. Las filas en 0 se descartan después, en el código.
    amount: float = Field(description="Monto positivo, sin signo")
    kind: Literal["expense", "income", "transfer"]
    currency: Literal["EUR", "PEN", "USD"] | None = None
    date: dt.date | None = Field(None, description="Fecha ISO (AAAA-MM-DD); null si no se menciona")
    payment_method: str | None = Field(None, description="Medio de pago (en transferencias: el de origen)")
    to_payment_method: str | None = Field(None, description="Solo transferencias: medio de destino")
    category: str | None = None


class Extraction(BaseModel):
    movements: list[ExtractedMovement]


class ImageMovement(ExtractedMovement):
    raw_description: str | None = Field(None, description="El comercio o concepto tal cual aparece en la imagen")
    currency_symbol: str | None = Field(
        None, description="El símbolo de moneda TAL CUAL está impreso junto al monto: '$', 'US$', 'S/', '€', 'EUR'"
    )
    card_last4: str | None = Field(None, description="Últimos 4 dígitos de la tarjeta ('****4821' → '4821')")
    paid_in_cash: bool = Field(False, description="True si se pagó en efectivo (ESPÈCES, EFECTIVO, CASH)")


class LabeledAmount(BaseModel):
    label: str = Field(description="La etiqueta tal cual: 'TOTAL TTC', 'A payer', 'Carte', 'Total Promotion'…")
    amount: float


class ImageExtraction(BaseModel):
    image_type: Literal["receipt", "bank_screenshot", "other"]
    movements: list[ImageMovement]
    receipt_amounts: list[LabeledAmount] = Field(
        default_factory=list,
        description="Solo boletas: TODAS las líneas de totales y pagos con su etiqueta, sin los productos",
    )


class LLMUnavailable(Exception):
    """Ningún modelo respondió (cuota agotada o caídos)."""


# ── Prompts ─────────────────────────────────────────────────────────────────────────────

COMMON_RULES = """- payment_method y to_payment_method: usa EXACTAMENTE un nombre de esta lista, o null:
  {methods}
- category: usa EXACTAMENTE un nombre de esta lista, o null si dudas:
  {categories}
- currency: EUR, PEN (soles) o USD (dólares). null si no se sabe.
- date: hoy es {today} ({weekday}). Resuelve "ayer", "el lunes", etc. null si no se sabe.
- description: corta y limpia, con mayúscula inicial ("Uber", "Café", "Lidl")."""

SYSTEM_PROMPT = (
    """Eres el extractor de movimientos de un bot de finanzas personales.
El usuario escribe (o dicta por audio) en español, a veces mezclado con francés o inglés, lo que
gastó o recibió. Devuelve SOLO un JSON con la lista de movimientos que menciona.

Reglas:
- kind: "expense" si pagó algo, "income" si recibió dinero, "transfer" si movió dinero entre
  SUS PROPIOS medios de pago (p. ej. "pasé 10 de BNP a N26").
- amount siempre positivo. Si un mensaje tiene varios gastos, devuelve un movimiento por gasto.
"""
    + COMMON_RULES
    + """
- Si el mensaje no describe ningún movimiento de dinero, devuelve {{"movements": []}}.
"""
)

IMAGE_PROMPT = (
    """Eres el extractor de movimientos de un bot de finanzas personales. Recibes una imagen y,
a veces, un comentario del usuario. Devuelve SOLO un JSON.

image_type:
- "receipt": boleta o ticket de compra (supermercado, restaurante; suelen estar en francés).
  Devuelve UN solo movimiento con lo que REALMENTE se cobró, nunca los productos uno por uno.
  El monto más fiable es el del comprobante de la tarjeta (MONTANT, "Carte", "CB") o "À PAYER";
  después TOTAL / TOTAL TTC. NUNCA uses "Total Promotion", "vous avez économisé", "Réduction",
  "Remise", el IVA (TVA, HT) ni el vuelto (RENDU). description = el nombre del comercio.
  kind = "expense". date = la fecha de la compra impresa en la boleta.
- "bank_screenshot": captura de una app bancaria con movimientos. Devuelve un movimiento por
  cada fila COMPLETA (ignora filas cortadas por el borde), saldos, totales y "saldo disponible".
  kind, fila por fila: monto con signo "-" (suele estar en rojo) = cargo = "expense";
  monto SIN "-" = abono, devolución o pago recibido = "income". Revisa el signo de cada fila.
  Ignora las filas con monto 0 (p. ej. "MANT. CUENTA S/ 0.00").
  Pagos de la tarjeta de crédito propia (category = "Credit card payments" si está en la lista):
  · vistos en la TARJETA ("PAGO BANCA MOVIL", "PAGO DEUDA PENDIENTE TC"): kind = "income";
  · vistos en la CUENTA que paga ("PAG.T.PROP.VISA", "DEUDA VISA"): kind = "expense".
  Impuestos y comisiones del banco ("IMPUESTO ITF", "MANT. CUENTA", "COMISION"):
  category = "Bank fees" si está en la lista.
  payment_method: si la captura es de una TARJETA DE CRÉDITO (el título dice "Tarjeta de crédito",
  "Visa", "Línea de crédito"…) y en la lista hay un medio de crédito de ese banco
  (p. ej. "BCP Crédito"), usa ESE. Si es de una cuenta (ahorros, sueldo) o de una tarjeta de
  DÉBITO, usa la cuenta de ese banco (p. ej. "BCP").
  La app del BCP (Perú) es azul oscuro y no siempre dice "BCP": su pantalla "Tarjeta de crédito"
  es el medio de crédito del BCP y su pantalla "Cuentas" es la cuenta "BCP". Sus filas traen
  códigos como "PAG.T.PROP.VISA.BM", "TRANSF.BCO.…", "IMPUESTO ITF", "TRAN.CTAS.TERC.BM".
- "other": cualquier otra cosa. Devuelve "movements": [].

Reglas:
- amount siempre positivo. Ojo con los decimales con coma ("14,60" = 14.60).
- date: en las capturas la fila suele venir sin año ("30 Noviembre"). Usa el año que deja la
  fecha en el pasado más cercano a hoy (si hay un título "Noviembre 2026", ese manda).
- currency_symbol: COPIA el símbolo que está impreso junto al monto de CADA fila, sin interpretarlo
  ("$", "US$", "S/", "€", "EUR"). Una captura puede mezclar símbolos. null si no hay símbolo.
- receipt_amounts (solo boletas): copia TODAS las líneas de montos que no son productos, con su
  etiqueta tal cual: TOTAL, TOTAL TTC, A payer, Carte, CB, MONTANT, Total Promotion,
  "vous avez économisé", Réduction, TVA, HT, Espèces, Rendu… El código elige cuál es el cobro.
- raw_description: el texto del comercio tal cual aparece ("UBER *TRIP HELP.UBER.COM").
- card_last4: los últimos 4 dígitos de la tarjeta. En las boletas francesas están en el comprobante
  de la tarjeta (CARTE BANCAIRE / DEBIT MASTERCARD / VISA), como una línea de asteriscos, # o X
  seguida de 4 dígitos: "************1234" → "1234", "###########1234" → "1234",
  "Card ****1234" → "1234", "XXXX XXXX XXXX 4821" → "4821". Búscala siempre. En una captura, si
  el número sale en el encabezado, ponlo en TODOS los movimientos. null si no se ve.
- paid_in_cash: true solo si dice ESPÈCES, EFECTIVO o CASH como forma de pago.
- Si el comentario del usuario dice el medio de pago o corrige algo, el comentario manda.
"""
    + COMMON_RULES
)

WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

# Palabras que Whisper debería reconocer bien: le sirven de pista de vocabulario.
WHISPER_HINT = "Gasto en Lidl, 14,60 euros con N26. Taxi 45 soles BCP crédito. Pasé 10 de BNP a Revolut."


def _prompt(template: str, methods: dict[str, str], categories: list[str], today: dt.date) -> str:
    return template.format(
        methods=json.dumps(list(methods), ensure_ascii=False),
        categories=json.dumps(categories, ensure_ascii=False),
        today=today.isoformat(),
        weekday=WEEKDAYS[today.weekday()],
    )


# ── Llamadas a los modelos ──────────────────────────────────────────────────────────────


def _api_key(settings: Settings, model: str) -> str | None:
    secret = settings.groq_api_key if model.startswith("groq/") else settings.gemini_api_key
    return secret.get_secret_value() if secret else None


def _litellm():
    # Import diferido: LiteLLM tarda varios segundos en cargarse, y así el bot arranca rápido
    # y solo lo paga la primera vez que un mensaje necesita el LLM.
    import litellm

    litellm.suppress_debug_info = True
    return litellm


# Si Groq dice "Please try again in 17.4s" (límite POR MINUTO), vale la pena esperar: es más rápido
# que Gemini. Si pide más que esto, es el límite POR DÍA y se pasa directo al respaldo.
# (Una foto descuenta ~2.060 tokens de 7.000 por minuto: la espera puede llegar a casi un minuto.)
MAX_RATE_LIMIT_WAIT = 60
RATE_LIMIT_RETRIES = 2
RETRY_AFTER = re.compile(r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s")


def retry_after_seconds(error: Exception) -> float | None:
    """Los segundos que pide esperar un error de límite de Groq, o None si no es ese error."""
    if type(error).__name__ != "RateLimitError" or not (m := RETRY_AFTER.search(str(error))):
        return None
    return int(m[1] or 0) * 60 + float(m[2])


async def _complete[T: BaseModel](
    models: tuple[str, ...], messages: list[dict], schema: type[T], settings: Settings
) -> T:
    """Prueba los modelos en orden y devuelve la primera respuesta que cumple el esquema."""
    for model in models:
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            try:
                response = await _litellm().acompletion(
                    model=model,
                    messages=messages,
                    response_format=schema,  # LiteLLM lo convierte en "json_schema" para el proveedor
                    api_key=_api_key(settings, model),
                    temperature=0,
                    timeout=45,
                )
                return schema.model_validate_json(response.choices[0].message.content)
            except Exception as e:  # cuota, red, JSON inválido (ValidationError)…: probar el siguiente
                log.warning("LLM %s falló: %s: %s", model, type(e).__name__, str(e)[:200])
                wait = retry_after_seconds(e)
                if attempt < RATE_LIMIT_RETRIES and wait is not None and wait <= MAX_RATE_LIMIT_WAIT:
                    log.info("Esperando %.0f s el límite por minuto de %s", wait, model)
                    await asyncio.sleep(wait + 1)
                    continue
                break
    raise LLMUnavailable


async def transcribe(audio: bytes, filename: str, settings: Settings) -> str:
    """Audio (la nota de voz .ogg de Telegram) → texto, con Whisper en Groq."""
    for model in (settings.llm_audio_model, settings.llm_audio_fallback_model):
        try:
            response = await _litellm().atranscription(
                model=model,
                file=(filename, audio),
                prompt=WHISPER_HINT,
                api_key=_api_key(settings, model),
                timeout=45,
            )
            return response.text.strip()
        except Exception as e:
            log.warning("Whisper %s falló: %s: %s", model, type(e).__name__, str(e)[:200])
    raise LLMUnavailable


# ── De la respuesta del modelo a borradores ─────────────────────────────────────────────


def _to_draft(
    m: ExtractedMovement,
    methods: dict[str, str],
    categories: list[str],
    today: dt.date,
    settings: Settings,
    *,
    method: str | None,
    raw_text: str,
    source: str,
    file_hash: str | None = None,
    method_hint: str | None = None,
) -> Draft:
    """Valida un movimiento del modelo y lo convierte en borrador. `method` ya viene resuelto."""
    to_method = m.to_payment_method if m.to_payment_method in methods else None
    kind = m.kind if (m.kind != "transfer" or (method and to_method and method != to_method)) else "expense"
    # Como en mi Notion: las transferencias se describen "Origen → Destino".
    description = f"{method} → {to_method}" if kind == "transfer" else m.description.strip()[:120]
    return Draft(
        description=description or "Sin descripción",
        amount=abs(Decimal(str(m.amount))).quantize(Decimal("0.01")),
        currency=m.currency or (methods[method] if method else settings.default_currency),
        currency_explicit=m.currency is not None,
        date=fix_year(m.date, today) if m.date else today,
        kind=kind,
        payment_method=method,
        to_payment_method=to_method if kind == "transfer" else None,
        category_guess=m.category if m.category in categories else None,
        raw_text=raw_text,
        source=source,
        file_hash=file_hash,
        method_hint=method_hint,
    )


# ── Decisiones con código sobre lo que el modelo transcribió ──────────────────────────────
#
# El modelo es bueno COPIANDO lo que ve, pero al INTERPRETAR cambia de opinión entre pasadas
# (con el mismo prompt, una vez lee "$" como dólares y otra como soles). Por eso, en lo que
# importa, el modelo transcribe ("$", "Total Promotion 7,24") y el código decide.

CURRENCY_SYMBOLS = {"$": "USD", "us$": "USD", "usd": "USD", "s/": "PEN", "s/.": "PEN", "pen": "PEN",
                    "€": "EUR", "eur": "EUR"}  # fmt: skip


def currency_from_symbol(symbol: str | None) -> str | None:
    """ "$" → USD, "S/" → PEN, "€" → EUR. Un "$" nunca es sol, aunque el banco sea peruano."""
    return CURRENCY_SYMBOLS.get((symbol or "").strip().lower().replace(" ", ""))


# Etiquetas de boleta, de la más fiable a la menos. Lo que el comprobante de la tarjeta dice que
# se cobró es lo que sale de la cuenta; "à payer" y "total" vienen después.
RECEIPT_TIERS = (
    ("montant", "carte", "cb", "card", "tender", "paiement", "debit"),
    ("payer",),
    ("total",),
)
# Nunca son lo cobrado: lo ahorrado, descuentos, impuestos, el efectivo entregado y el vuelto.
RECEIPT_NEVER = ("promotion", "econom", "remise", "reduc", "rendu", "eligible", "tva", "ht", "especes",
                 "espece", "cash", "points", "fidelite", "articles", "lignes")  # fmt: skip


def pick_receipt_total(amounts: list[LabeledAmount]) -> Decimal | None:
    """El monto cobrado de una boleta, elegido por etiqueta. None si ninguna etiqueta sirve."""
    for tier in RECEIPT_TIERS:
        for a in amounts:
            words = re.findall(r"[a-z]+", normalize(a.label))
            banned = any(w.startswith(RECEIPT_NEVER) for w in words)
            if a.amount > 0 and not banned and any(w.startswith(tier) for w in words):
                return Decimal(str(a.amount)).quantize(Decimal("0.01"))
    return None


def fix_year(date: dt.date, today: dt.date) -> dt.date:
    """Corrige el año que el modelo supone mal cuando la imagen no lo muestra ("30 Noviembre").

    Un gasto no puede ser del futuro, y casi nunca de hace más de un año. Si la fecha cae fuera
    de esa ventana, se toma el MISMO día y mes en el año más reciente que no sea futuro.
    Si ni así encaja (o es un 29/02 imposible), se usa hoy.
    """
    if today - dt.timedelta(days=366) <= date <= today + dt.timedelta(days=3):
        return date
    for year in (today.year, today.year - 1):
        try:
            candidate = date.replace(year=year)
        except ValueError:  # 29 de febrero en un año no bisiesto
            continue
        if candidate <= today + dt.timedelta(days=3):
            return candidate
    return today


def _nonzero(m: ExtractedMovement) -> bool:
    """Una fila en 0,00 (o un monto que redondea a 0) no es un movimiento: se descarta."""
    return abs(Decimal(str(m.amount))).quantize(Decimal("0.01")) != 0


def resolve_image_method(
    m: ImageMovement, methods: dict[str, str], cards: dict[str, str], caption: str
) -> tuple[str | None, str | None]:
    """Qué medio de pago le toca a un movimiento leído de una imagen, y por qué.

    De la pista más fiable a la menos:
    1. Lo que yo escribí en el comentario de la foto ("n26") → manda siempre.
    2. Los últimos 4 dígitos de la tarjeta impresos en la boleta → la tarjeta registrada con ellos.
    3. "ESPÈCES" / "EFECTIVO" → mi medio "Efectivo".
    4. Lo que propuso el modelo, si es un nombre de mi lista.
    El "por qué" se muestra al confirmar la foto: así sé cuánto fiarme.
    """
    if caption and (named := find_method(caption, list(methods))):
        return named, "lo escribiste en el comentario"
    if m.card_last4 and (last4 := "".join(c for c in m.card_last4 if c.isdigit())[-4:]) in cards:
        return cards[last4], f"la imagen dice ****{last4}"
    if m.paid_in_cash and (cash := next((n for n in methods if normalize(n) == "efectivo"), None)):
        return cash, "pagado en efectivo"
    if m.payment_method in methods:
        return m.payment_method, "lo dedujo la IA"
    return None, None


async def extract(
    text: str,
    methods: dict[str, str],
    categories: list[str],
    today: dt.date,
    settings: Settings,
    source: str = "text",
) -> list[Draft]:
    """Pide al LLM los movimientos de un texto (escrito o transcrito) y los valida."""
    messages = [
        {"role": "system", "content": _prompt(SYSTEM_PROMPT, methods, categories, today)},
        {"role": "user", "content": text},
    ]
    models = (settings.llm_text_model, settings.llm_fallback_model)
    extraction = await _complete(models, messages, Extraction, settings)
    single = len(extraction.movements) == 1
    return [
        _to_draft(
            m,
            methods,
            categories,
            today,
            settings,
            method=resolve_text_method(m.payment_method, text if single else None, methods),
            raw_text=text,
            source=source,
        )
        for m in extraction.movements
        if _nonzero(m)
    ]


def resolve_text_method(llm_method: str | None, text: str | None, methods: dict[str, str]) -> str | None:
    """El medio de pago de un movimiento sacado de texto o audio.

    1. Lo que dijo el modelo, si es uno de mis medios (sin importar mayúsculas: "n26" → "N26").
    2. Si el modelo no lo dio, lo busco yo en el texto ("Oye, kebab 12 N26." → "N26").
       Solo cuando el mensaje tiene un único movimiento: con varios, el medio que aparece
       en el texto podría ser de otro movimiento.
    """
    if llm_method:
        by_norm = {normalize(n): n for n in methods}
        if found := by_norm.get(normalize(llm_method)) or find_method(llm_method, list(methods)):
            return found
    return find_method(text, list(methods)) if text else None


async def extract_image(
    image: bytes,
    mime: str,
    caption: str,
    methods: dict[str, str],
    cards: dict[str, str],
    categories: list[str],
    today: dt.date,
    settings: Settings,
    file_hash: str | None = None,
) -> list[Draft]:
    """Foto de boleta o captura bancaria → borradores. `cards` = {últimos 4 dígitos: medio}.

    La imagen viaja al modelo como data URL en base64 y no se guarda en ningún sitio.
    """
    url = f"data:{mime};base64,{base64.b64encode(image).decode()}"
    user_content = [
        {"type": "text", "text": f"Comentario del usuario: {caption}" if caption else "Sin comentario."},
        {"type": "image_url", "image_url": {"url": url}},
    ]
    messages = [
        {"role": "system", "content": _prompt(IMAGE_PROMPT, methods, categories, today)},
        {"role": "user", "content": user_content},
    ]
    models = (settings.llm_vision_model, settings.llm_fallback_model)
    extraction = await _complete(models, messages, ImageExtraction, settings)
    movements = [m for m in extraction.movements if _nonzero(m)]
    if extraction.image_type == "receipt":
        movements = movements[:1]  # una boleta = un gasto (el total), nunca sus productos
        total = pick_receipt_total(extraction.receipt_amounts)
        if movements and total is not None:
            movements[0].amount = float(total)
    elif extraction.image_type == "other":
        movements = []
    for m in movements:
        m.currency = currency_from_symbol(m.currency_symbol) or m.currency
    drafts = []
    for m in movements:
        method, hint = resolve_image_method(m, methods, cards, caption)
        drafts.append(
            _to_draft(
                m,
                methods,
                categories,
                today,
                settings,
                method=method,
                raw_text=m.raw_description or caption,
                source="photo",
                file_hash=file_hash,
                method_hint=hint,
            )
        )
    return drafts
