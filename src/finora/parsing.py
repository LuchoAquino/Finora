"""Texto → borrador de movimiento.

Dos caminos:
1. **Rápido (este archivo, sin LLM):** mensajes simples como "lidl 14.60 n26",
   "almuerzo 18 soles efectivo ayer" o "+500 sueldo bnp". Es instantáneo, exacto y gratis:
   no gasta cuota de Groq (100 peticiones al día).
2. **LLM (finora/llm.py):** todo lo que el camino rápido no entiende con seguridad
   (varios montos, "le pasé 10 a N26 desde BNP", "me devolvieron…").

Regla de oro del camino rápido: ante la duda, devuelve None y deja que decida el LLM.
Mejor gastar una petición que guardar un monto equivocado.
"""

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

Kind = Literal["expense", "income", "transfer"]


@dataclass
class Draft:
    """Un movimiento propuesto, todavía sin confirmar ni categoría elegida."""

    description: str
    amount: Decimal  # siempre positivo aquí; el signo lo da `kind`
    currency: str
    date: dt.date
    kind: Kind = "expense"
    payment_method: str | None = None  # nombre de uno de mis medios de pago
    to_payment_method: str | None = None  # solo transferencias: a dónde va el dinero
    category_guess: str | None = None  # la categoría que propone el LLM, si la hay
    currency_explicit: bool = False  # True si el mensaje dijo la moneda ("soles", "€")
    raw_text: str = ""
    source: str = "text"  # text / audio / photo
    file_hash: str | None = None  # sha256 de la foto: para detectar reenvíos (fase 4)
    method_hint: str | None = None  # foto: por qué se eligió el medio ("la imagen dice ****1234")
    duplicate_checked: bool = False  # True si ya pasó por la pregunta de duplicados (fase 4)

    @property
    def signed_amount(self) -> Decimal:
        return self.amount if self.kind == "income" else -self.amount


CURRENCY_WORDS = {
    "EUR": {"€", "eur", "euro", "euros"},
    "PEN": {"s/", "s/.", "sol", "soles", "pen"},
    "USD": {"$", "usd", "dolar", "dolares", "us$"},
}
FILLER = {"con", "en", "por", "de", "pague", "gaste", "compre", "el", "la", "un", "una"}
NEEDS_LLM = {  # palabras que cambian el sentido: mejor que lo interprete el LLM
    "y", "recibi", "devolvieron", "devolvio", "pagaron", "pago", "transferi", "pase", "pasé", "desde", "a",
    "debo", "debe", "presté", "preste",
}  # fmt: skip
AMOUNT = re.compile(r"^(?P<pre>s/\.?|us\$|\$|€)?(?P<num>[+-]?\d+(?:[.,]\d{1,2})?)(?P<post>€|\$)?$")
DATE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$")


def normalize(text: str) -> str:
    """Minúsculas y sin tildes: "Crédito" → "credito"."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def method_aliases(names: list[str]) -> list[tuple[str, str]]:
    """Formas de nombrar cada medio de pago, de la más larga a la más corta.

    "BCP Crédito" → "bcp credito", "credito"; "BNP Paribas" → "bnp paribas", "bnp", "paribas".
    Un alias que comparten dos medios ("bcp" en "BCP" y "BCP Crédito") solo vale para el
    medio que se llama exactamente así.
    """
    candidates: dict[str, set[str]] = {}
    for name in names:
        full = normalize(name)
        for alias in {full, *full.split()}:
            candidates.setdefault(alias, set()).add(name)
    if any(normalize(n) == "efectivo" for n in names):
        candidates.setdefault("cash", set()).add(next(n for n in names if normalize(n) == "efectivo"))
    aliases = []
    for alias, owners in candidates.items():
        exact = [n for n in owners if normalize(n) == alias]
        if len(owners) == 1 or exact:
            aliases.append((alias, exact[0] if exact else next(iter(owners))))
    return sorted(aliases, key=lambda a: -len(a[0]))


def find_method(text: str, names: list[str]) -> str | None:
    """El medio de pago que nombra el texto ("con la bcp crédito" → "BCP Crédito"), o None."""
    norm = f" {re.sub(r'[^a-z0-9 ]', ' ', normalize(text))} "
    for alias, name in method_aliases(names):
        if f" {alias} " in norm:
            return name
    return None


def quick_parse(text: str, methods: dict[str, str], today: dt.date, default_currency: str = "EUR") -> Draft | None:
    """Intenta entender un mensaje simple. `methods` = {nombre: moneda por defecto}."""
    norm = f" {normalize(text).strip()} "

    method = find_method(text, list(methods))
    # Se quita el alias del texto para que no termine en la descripción. Si solo aparece
    # pegado a un signo ("n26."), el camino rápido no se arriesga y el medio queda vacío.
    alias = next((a for a, n in method_aliases(list(methods)) if n == method and f" {a} " in norm), None)
    if alias:
        norm = norm.replace(f" {alias} ", " ", 1)
    else:
        method = None

    tokens = norm.split()
    if any(t in NEEDS_LLM for t in tokens):
        return None

    amounts, currency, date, words = [], None, today, []
    for tok in tokens:
        if m := AMOUNT.match(tok):
            amounts.append(m)
            symbol = m["pre"] or m["post"]
            if symbol:
                currency = next(c for c, ws in CURRENCY_WORDS.items() if symbol in ws)
        elif any(tok in ws for ws in CURRENCY_WORDS.values()):
            currency = next(c for c, ws in CURRENCY_WORDS.items() if tok in ws)
        elif tok == "hoy":
            date = today
        elif tok == "ayer":
            date = today - dt.timedelta(days=1)
        elif tok == "anteayer":
            date = today - dt.timedelta(days=2)
        elif d := DATE.match(tok):
            day, month, year = int(d[1]), int(d[2]), d[3]
            year = (int(year) + 2000 if len(year) == 2 else int(year)) if year else today.year
            try:
                date = dt.date(year, month, day)
            except ValueError:
                return None
        elif tok not in FILLER:
            words.append(tok)

    if len(amounts) != 1 or not words:
        return None
    try:
        value = Decimal(amounts[0]["num"].replace(",", "."))
    except InvalidOperation:
        return None
    if value == 0:
        return None

    original_words = [w for w in text.split() if normalize(w) in words]
    description = " ".join(original_words) or " ".join(words)
    return Draft(
        description=description[:1].upper() + description[1:],
        amount=abs(value).quantize(Decimal("0.01")),
        currency=currency or (methods[method] if method else default_currency),
        currency_explicit=currency is not None,
        date=date,
        kind="income" if value > 0 and amounts[0]["num"].startswith("+") else "expense",
        payment_method=method,
        raw_text=text,
    )
