"""The LLM path: free text, audio or photos → list of transactions.

Used when finora.parsing.quick_parse doesn't understand the message for sure, and always for audio
and photos.
- **Structured output:** the model has to answer with a JSON that follows a Pydantic schema
  (`Extraction` or `ImageExtraction`). If it doesn't, it is rejected: free text is never saved.
- **Closed lists:** the model can only choose payment methods and categories from MY lists; if it
  makes up a name, it is dropped (left empty, and the bot asks).
- **Fallback:** if Groq fails (quota used up, outage), Gemini is tried (or, for audio, Groq's other
  Whisper, which has its own quota).

Three inputs, one ending:
    text  ──────────────────────────▶ extract()       ─┐
    audio ──▶ transcribe() (Whisper) ─▶ extract()       ├─▶ _to_draft() ─▶ list[Draft]
    photo ──▶ extract_image() (vision model) ──────────┘

Groq and Gemini are called with `finora.llm_client` (their OpenAI-compatible APIs): changing the
model means changing its name in .env, without touching the code.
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

from finora import llm_client
from finora.config import Settings
from finora.parsing import Draft, find_method, normalize

log = logging.getLogger(__name__)


# ── Schemas the model must follow ───────────────────────────────────────────────────────


class ExtractedMovement(BaseModel):
    description: str = Field(description="Short, clean name of the expense or income, e.g. 'Uber' or 'Lunch'")
    # Not validated as > 0 here: if the model returns a row with 0 (e.g. "MANT. CUENTA S/ 0.00"), it
    # shouldn't invalidate the WHOLE answer. Rows with 0 are dropped later, in code.
    amount: float = Field(description="Positive amount, without a sign")
    kind: Literal["expense", "income", "transfer"]
    currency: Literal["EUR", "PEN", "USD"] | None = None
    date: dt.date | None = Field(None, description="ISO date (YYYY-MM-DD); null if not mentioned")
    payment_method: str | None = Field(None, description="Payment method (for transfers: the source)")
    to_payment_method: str | None = Field(None, description="Transfers only: the destination method")
    category: str | None = None


class Extraction(BaseModel):
    movements: list[ExtractedMovement]


class ImageMovement(ExtractedMovement):
    raw_description: str | None = Field(None, description="The shop or concept exactly as it appears in the image")
    currency_symbol: str | None = Field(
        None, description="The currency symbol EXACTLY as printed next to the amount: '$', 'US$', 'S/', '€', 'EUR'"
    )
    card_last4: str | None = Field(None, description="Last 4 digits of the card ('****4821' → '4821')")
    paid_in_cash: bool = Field(False, description="True if it was paid in cash (ESPÈCES, EFECTIVO, CASH)")


class LabeledAmount(BaseModel):
    label: str = Field(description="The label exactly as printed: 'TOTAL TTC', 'A payer', 'Carte', 'Total Promotion'…")
    amount: float


class ImageExtraction(BaseModel):
    image_type: Literal["receipt", "bank_screenshot", "other"]
    movements: list[ImageMovement]
    receipt_amounts: list[LabeledAmount] = Field(
        default_factory=list,
        description="Receipts only: ALL the lines with totals and payments with their label, without the products",
    )


class LLMUnavailable(Exception):
    """No model answered (quota used up or down)."""


# ── Prompts ─────────────────────────────────────────────────────────────────────────────

COMMON_RULES = """- payment_method and to_payment_method: use EXACTLY one name from this list, or null:
  {methods}
- category: use EXACTLY one name from this list, or null if in doubt:
  {categories}
- currency: EUR, PEN (soles) or USD (dollars). null if unknown.
- date: today is {today} ({weekday}). Resolve "yesterday", "on Monday", "ayer", etc. null if unknown.
- description: short and clean, starting with a capital letter ("Uber", "Coffee", "Lidl"). Keep the
  language the user wrote in."""

SYSTEM_PROMPT = (
    """You extract transactions for a personal finance bot.
The user writes (or dictates) in English or Spanish, sometimes mixed with French, what they spent or
received. Return ONLY a JSON with the list of transactions they mention.

Rules:
- kind: "expense" if they paid for something, "income" if they received money, "transfer" if they moved
  money between THEIR OWN payment methods (e.g. "I moved 10 from BNP to N26", "pasé 10 de BNP a N26").
- amount is always positive. If a message has several expenses, return one transaction per expense.
- "efectivo" is cash and "crédito" is credit: match them to the names in the list.
"""
    + COMMON_RULES
    + """
- If the message describes no money transaction, return {{"movements": []}}.
"""
)

IMAGE_PROMPT = (
    """You extract transactions for a personal finance bot. You receive an image and, sometimes, a
comment from the user. Return ONLY a JSON.

image_type:
- "receipt": a purchase receipt or ticket (supermarket, restaurant; usually in French).
  Return ONE single transaction with what was ACTUALLY charged, never the products one by one.
  The most reliable amount is the one on the card slip (MONTANT, "Carte", "CB") or "À PAYER";
  then TOTAL / TOTAL TTC. NEVER use "Total Promotion", "vous avez économisé", "Réduction",
  "Remise", VAT (TVA, HT) or the change (RENDU). description = the name of the shop.
  kind = "expense". date = the purchase date printed on the receipt.
- "bank_screenshot": a screenshot of a banking app with transactions. Return one transaction for
  each COMPLETE row (ignore rows cut off by the edge, balances, totals and "saldo disponible").
  kind, row by row: an amount with a "-" sign (usually in red) = charge = "expense";
  an amount WITHOUT "-" = credit, refund or payment received = "income". Check the sign of each row.
  Ignore rows with amount 0 (e.g. "MANT. CUENTA S/ 0.00").
  Payments of the user's own credit card (category = "Credit card payments" if it is in the list):
  · seen on the CARD ("PAGO BANCA MOVIL", "PAGO DEUDA PENDIENTE TC"): kind = "income";
  · seen on the ACCOUNT that pays ("PAG.T.PROP.VISA", "DEUDA VISA"): kind = "expense".
  Bank taxes and fees ("IMPUESTO ITF", "MANT. CUENTA", "COMISION"):
  category = "Bank fees" if it is in the list.
  payment_method: if the screenshot is of a CREDIT CARD (the title says "Tarjeta de crédito", "Visa",
  "Línea de crédito"…) and the list has a credit method of that bank (e.g. "BCP Credit"), use THAT
  one. If it is an account (savings, salary) or a DEBIT card, use that bank's account (e.g. "BCP").
  The BCP app (Peru) is dark blue and doesn't always say "BCP": its "Tarjeta de crédito" screen is
  BCP's credit method and its "Cuentas" screen is the "BCP" account. Its rows have codes like
  "PAG.T.PROP.VISA.BM", "TRANSF.BCO.…", "IMPUESTO ITF", "TRAN.CTAS.TERC.BM".
- "other": anything else. Return "movements": [].

Rules:
- amount is always positive. Watch out for decimal commas ("14,60" = 14.60).
- date: in screenshots the row usually comes without a year ("30 Noviembre"). Use the year that puts
  the date in the past closest to today (if there is a title like "Noviembre 2026", that one wins).
- currency_symbol: COPY the symbol printed next to the amount of EACH row, without interpreting it
  ("$", "US$", "S/", "€", "EUR"). One screenshot can mix symbols. null if there is no symbol.
- receipt_amounts (receipts only): copy ALL the lines with amounts that are not products, with their
  label exactly as printed: TOTAL, TOTAL TTC, A payer, Carte, CB, MONTANT, Total Promotion,
  "vous avez économisé", Réduction, TVA, HT, Espèces, Rendu… The code picks which one was charged.
- raw_description: the shop's text exactly as it appears ("UBER *TRIP HELP.UBER.COM").
- card_last4: the last 4 digits of the card. On French receipts they are on the card slip
  (CARTE BANCAIRE / DEBIT MASTERCARD / VISA), as a line of asterisks, # or X followed by 4 digits:
  "************1234" → "1234", "###########1234" → "1234", "Card ****1234" → "1234",
  "XXXX XXXX XXXX 4821" → "4821". Always look for it. In a screenshot, if the number is in the
  header, put it in ALL the transactions. null if it can't be seen.
- paid_in_cash: true only if it says ESPÈCES, EFECTIVO or CASH as the way of paying.
- If the user's comment says the payment method or corrects something, the comment wins.
"""
    + COMMON_RULES
)

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Words Whisper should recognize well: they work as a vocabulary hint, in the two languages I speak.
WHISPER_HINT = "Lidl, 14.60 euros with N26. Taxi 45 soles BCP credit. Pasé 10 de BNP a Revolut. Kebab 12, efectivo."


def _prompt(template: str, methods: dict[str, str], categories: list[str], today: dt.date) -> str:
    return template.format(
        methods=json.dumps(list(methods), ensure_ascii=False),
        categories=json.dumps(categories, ensure_ascii=False),
        today=today.isoformat(),
        weekday=WEEKDAYS[today.weekday()],
    )


# ── Calls to the models ─────────────────────────────────────────────────────────────────


# If Groq says "Please try again in 17.4s" (the limit PER MINUTE), it is worth waiting: it is faster
# than Gemini. If it asks for more than this, it is the limit PER DAY and the fallback is used.
# (A photo takes ~2,060 tokens out of 7,000 per minute: the wait can be almost a minute.)
MAX_RATE_LIMIT_WAIT = 60
RATE_LIMIT_RETRIES = 2
RETRY_AFTER = re.compile(r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s")


def retry_after_seconds(error: Exception) -> float | None:
    """The seconds a Groq limit error asks to wait, or None if it isn't that error."""
    if not isinstance(error, llm_client.RateLimitError) or not (m := RETRY_AFTER.search(str(error))):
        return None
    return int(m[1] or 0) * 60 + float(m[2])


async def _complete[T: BaseModel](
    models: tuple[str, ...], messages: list[dict], schema: type[T], settings: Settings
) -> T:
    """Tries the models in order and returns the first answer that follows the schema."""
    for model in models:
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            try:
                content = await llm_client.chat_json(model, messages, schema, settings, timeout=45)
                return schema.model_validate_json(content)
            except Exception as e:  # quota, network, invalid JSON (ValidationError)…: try the next one
                log.warning("LLM %s failed: %s: %s", model, type(e).__name__, str(e)[:200])
                wait = retry_after_seconds(e)
                if attempt < RATE_LIMIT_RETRIES and wait is not None and wait <= MAX_RATE_LIMIT_WAIT:
                    log.info("Waiting %.0f s for the per-minute limit of %s", wait, model)
                    await asyncio.sleep(wait + 1)
                    continue
                break
    raise LLMUnavailable


async def transcribe(audio: bytes, filename: str, settings: Settings) -> str:
    """Audio (Telegram's .ogg voice note) → text, with Whisper on Groq."""
    for model in (settings.llm_audio_model, settings.llm_audio_fallback_model):
        try:
            text = await llm_client.transcription(model, audio, filename, WHISPER_HINT, settings, timeout=45)
            return text.strip()
        except Exception as e:
            log.warning("Whisper %s failed: %s: %s", model, type(e).__name__, str(e)[:200])
    raise LLMUnavailable


# ── From the model's answer to drafts ───────────────────────────────────────────────────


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
    """Validates a transaction from the model and turns it into a draft. `method` comes already resolved."""
    to_method = m.to_payment_method if m.to_payment_method in methods else None
    kind = m.kind if (m.kind != "transfer" or (method and to_method and method != to_method)) else "expense"
    # As in my Notion: transfers are described as "Source → Destination".
    description = f"{method} → {to_method}" if kind == "transfer" else m.description.strip()[:120]
    return Draft(
        description=description or "No description",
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


# ── Decisions made in code about what the model transcribed ───────────────────────────────
#
# The model is good at COPYING what it sees, but when INTERPRETING it changes its mind between runs
# (with the same prompt, one time it reads "$" as dollars and another as soles). So, where it
# matters, the model transcribes ("$", "Total Promotion 7,24") and the code decides.

CURRENCY_SYMBOLS = {"$": "USD", "us$": "USD", "usd": "USD", "s/": "PEN", "s/.": "PEN", "pen": "PEN",
                    "€": "EUR", "eur": "EUR"}  # fmt: skip


def currency_from_symbol(symbol: str | None) -> str | None:
    """ "$" → USD, "S/" → PEN, "€" → EUR. A "$" is never soles, even if the bank is Peruvian."""
    return CURRENCY_SYMBOLS.get((symbol or "").strip().lower().replace(" ", ""))


# Receipt labels, from the most reliable to the least. What the card slip says was charged is what
# leaves the account; "à payer" and "total" come after.
RECEIPT_TIERS = (
    ("montant", "carte", "cb", "card", "tender", "paiement", "debit"),
    ("payer",),
    ("total",),
)
# Never the amount charged: savings, discounts, taxes, the cash handed over and the change.
RECEIPT_NEVER = ("promotion", "econom", "remise", "reduc", "rendu", "eligible", "tva", "ht", "especes",
                 "espece", "cash", "points", "fidelite", "articles", "lignes")  # fmt: skip


def pick_receipt_total(amounts: list[LabeledAmount]) -> Decimal | None:
    """The amount charged on a receipt, chosen by label. None if no label is useful."""
    for tier in RECEIPT_TIERS:
        for a in amounts:
            words = re.findall(r"[a-z]+", normalize(a.label))
            banned = any(w.startswith(RECEIPT_NEVER) for w in words)
            if a.amount > 0 and not banned and any(w.startswith(tier) for w in words):
                return Decimal(str(a.amount)).quantize(Decimal("0.01"))
    return None


def fix_year(date: dt.date, today: dt.date) -> dt.date:
    """Fixes the year the model guesses wrong when the image doesn't show it ("30 Noviembre").

    An expense can't be in the future, and is almost never more than a year old. If the date falls
    outside that window, the SAME day and month are taken in the most recent year that isn't in the
    future. If that doesn't fit either (or it is an impossible 29/02), today is used.
    """
    if today - dt.timedelta(days=366) <= date <= today + dt.timedelta(days=3):
        return date
    for year in (today.year, today.year - 1):
        try:
            candidate = date.replace(year=year)
        except ValueError:  # 29 February in a non-leap year
            continue
        if candidate <= today + dt.timedelta(days=3):
            return candidate
    return today


def _nonzero(m: ExtractedMovement) -> bool:
    """A row with 0.00 (or an amount that rounds to 0) is not a transaction: it is dropped."""
    return abs(Decimal(str(m.amount))).quantize(Decimal("0.01")) != 0


def resolve_image_method(
    m: ImageMovement, methods: dict[str, str], cards: dict[str, str], caption: str
) -> tuple[str | None, str | None]:
    """Which payment method a transaction read from an image gets, and why.

    From the most reliable clue to the least:
    1. What I wrote in the photo's caption ("n26") → always wins.
    2. The last 4 digits of the card printed on the receipt → the card registered with them.
    3. "ESPÈCES" / "EFECTIVO" → my "Cash" method.
    4. What the model proposed, if it is a name in my list.
    The "why" is shown when confirming the photo: that way I know how much to trust it.
    """
    if caption and (named := find_method(caption, list(methods))):
        return named, "you wrote it in the caption"
    if m.card_last4 and (last4 := "".join(c for c in m.card_last4 if c.isdigit())[-4:]) in cards:
        return cards[last4], f"the image says ****{last4}"
    if m.paid_in_cash and (cash := next((n for n in methods if normalize(n) == "cash"), None)):
        return cash, "paid in cash"
    if m.payment_method in methods:
        return m.payment_method, "guessed by the AI"
    return None, None


async def extract(
    text: str,
    methods: dict[str, str],
    categories: list[str],
    today: dt.date,
    settings: Settings,
    source: str = "text",
) -> list[Draft]:
    """Asks the LLM for the transactions in a text (written or transcribed) and validates them."""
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
    """The payment method of a transaction taken from text or audio.

    1. What the model said, if it is one of my methods (ignoring case: "n26" → "N26").
    2. If the model didn't give one, I look for it in the text ("Hey, kebab 12 N26." → "N26").
       Only when the message has a single transaction: with several, the method in the text could
       belong to another one.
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
    """Photo of a receipt or bank screenshot → drafts. `cards` = {last 4 digits: method}.

    The image travels to the model as a base64 data URL and is not stored anywhere.
    """
    url = f"data:{mime};base64,{base64.b64encode(image).decode()}"
    user_content = [
        {"type": "text", "text": f"User's comment: {caption}" if caption else "No comment."},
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
        movements = movements[:1]  # one receipt = one expense (the total), never its products
        total = pick_receipt_total(extraction.receipt_amounts)
        if movements and total is not None:
            movements[0].amount = float(total)
    elif extraction.image_type == "other":
        movements = []
    for m in movements:
        # In a screenshot without a symbol, the payment method's currency is safer than the model's guess
        # (it copied "$" and guessed EUR). Receipts show no method most times, so there the guess stays.
        guess = m.currency if extraction.image_type == "receipt" else None
        m.currency = currency_from_symbol(m.currency_symbol) or guess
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
