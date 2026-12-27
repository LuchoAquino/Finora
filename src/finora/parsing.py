"""Text → draft of a transaction. It understands English and Spanish.

Two paths:
1. **Fast (this file, no LLM):** simple messages like "lidl 14.60 n26", "lunch 18 soles cash
   yesterday" or "+500 sueldo bnp". It is instant, exact and free: it spends no Groq quota.
2. **LLM (finora/llm.py):** everything the fast path doesn't understand for sure
   (several amounts, "I moved 10 to N26 from BNP", "they paid me back…").

Golden rule of the fast path: when in doubt, return None and let the LLM decide.
Better to spend a request than to save a wrong amount.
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
    """A proposed transaction, still not confirmed and without a chosen category."""

    description: str
    amount: Decimal  # always positive here; `kind` gives the sign
    currency: str
    date: dt.date
    kind: Kind = "expense"
    payment_method: str | None = None  # the name of one of my payment methods
    to_payment_method: str | None = None  # transfers only: where the money goes
    category_guess: str | None = None  # the category proposed by the LLM, if any
    currency_explicit: bool = False  # True if the message said the currency ("soles", "€")
    raw_text: str = ""
    source: str = "text"  # text / audio / photo
    file_hash: str | None = None  # sha256 of the photo: to detect the same one sent again
    method_hint: str | None = None  # photo: why this method was chosen ("the image says ****1234")
    duplicate_checked: bool = False  # True if it already went through the duplicate question

    @property
    def signed_amount(self) -> Decimal:
        return self.amount if self.kind == "income" else -self.amount


CURRENCY_WORDS = {
    "EUR": {"€", "eur", "euro", "euros"},
    "PEN": {"s/", "s/.", "sol", "soles", "pen"},
    "USD": {"$", "usd", "us$", "dollar", "dollars", "dolar", "dolares"},
}
DAYS_AGO = {"today": 0, "hoy": 0, "yesterday": 1, "ayer": 1, "anteayer": 2}
FILLER = {
    "with", "in", "on", "at", "for", "of", "by", "the", "an", "paid", "spent", "bought", "using",
    "con", "en", "por", "de", "pague", "gaste", "compre", "el", "la", "un", "una",
}  # fmt: skip
NEEDS_LLM = {  # words that change the meaning: better let the LLM interpret them
    "and", "got", "received", "refund", "refunded", "returned", "back", "transfer", "transferred", "moved", "sent",
    "from", "to", "me", "owe", "owes", "lent", "borrowed", "before", "ago", "last",
    "y", "recibi", "devolvieron", "devolvio", "pagaron", "pago", "transferi", "pase", "desde", "a", "debo", "debe",
    "preste",
}  # fmt: skip
# The same payment method in the other language: "Cash" is also "efectivo", "BCP Credit" is also "bcp crédito".
SYNONYMS = {"cash": "efectivo", "credit": "credito"}
AMOUNT = re.compile(r"^(?P<pre>s/\.?|us\$|\$|€)?(?P<num>[+-]?\d+(?:[.,]\d{1,2})?)(?P<post>€|\$)?$")
DATE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$")


def normalize(text: str) -> str:
    """Lowercase and without accents: "Crédito" → "credito"."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def method_aliases(names: list[str]) -> list[tuple[str, str]]:
    """Ways to name each payment method, from the longest to the shortest.

    "BCP Credit" → "bcp credit", "credit"; "BNP Paribas" → "bnp paribas", "bnp", "paribas".
    An alias shared by two methods ("bcp" in "BCP" and "BCP Credit") only counts for the method that
    is called exactly that.
    """
    candidates: dict[str, set[str]] = {}
    for name in names:
        full = normalize(name)
        for alias in {full, *full.split()}:
            translated = " ".join(SYNONYMS.get(word, word) for word in alias.split())
            for form in {alias, translated}:
                candidates.setdefault(form, set()).add(name)
    aliases = []
    for alias, owners in candidates.items():
        exact = [n for n in owners if normalize(n) == alias]
        if len(owners) == 1 or exact:
            aliases.append((alias, exact[0] if exact else next(iter(owners))))
    return sorted(aliases, key=lambda a: -len(a[0]))


def find_method(text: str, names: list[str]) -> str | None:
    """The payment method named in the text ("with bcp credit" → "BCP Credit"), or None."""
    norm = f" {re.sub(r'[^a-z0-9 ]', ' ', normalize(text))} "
    for alias, name in method_aliases(names):
        if f" {alias} " in norm:
            return name
    return None


def quick_parse(text: str, methods: dict[str, str], today: dt.date, default_currency: str = "EUR") -> Draft | None:
    """Tries to understand a simple message. `methods` = {name: default currency}."""
    norm = f" {normalize(text).strip()} "

    method = find_method(text, list(methods))
    # The alias is removed from the text so it doesn't end up in the description. If it only appears
    # attached to a sign ("n26."), the fast path takes no risks and the method is left empty.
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
        elif tok in DAYS_AGO:
            date = today - dt.timedelta(days=DAYS_AGO[tok])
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
