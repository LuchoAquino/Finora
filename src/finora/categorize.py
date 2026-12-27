"""The ⭐: which category to suggest for a new transaction.

The category is always asked (plan §2); this only decides which button goes first with a ⭐.
Order of preference:
1. My history with the same description ("lidl" → the category I used most for Lidl).
2. My history with a similar description (fuzzy matching with rapidfuzz:
   "Carrefour City" ≈ "Carrefour").
3. The one the LLM proposed, if the message went through it.
4. None: the buttons are shown without a ⭐.

Measured on my history (docs/log, phase 0), steps 1 and 2 were right 82% of the time when there was history.
"""

import re
import unicodedata
from collections import Counter, defaultdict

from rapidfuzz import fuzz, process

OWN_TRANSFER = "Own transfer"  # the category for moving money between my own accounts
FUZZY_MIN_SCORE = 88  # 0-100; below this, "similar" is no longer reliable

# Fixed rules for the banks' codes: they beat the history because they are unambiguous.
BANK_RULES = (
    (r"\bITF\b|MANT\. CUENTA|COMMISSIONS|COTISATION|FRAIS|\bFee for\b", "Bank fees"),
    (r"PAG\.T\.PROP\.VISA|DEUDA VISA|PAGO BANCA MOVIL|PAGO DEUDA PENDIENTE", "Credit card payments"),
    # BCP card: interest, fees and insurance, which come as loose text at the end of the detail.
    (r"^(?:INTERESES|COMISION (?:POR|ANUAL)|ENVIO FISICO|GASTO MENSUAL)\b", "Bank fees"),
    # Transfers between my accounts: the reference N26/Revolut write, or BCP's "cuentas propias".
    (r"Sent from (?:N26|Revolut|BNP)|Enviada desde|Envoy[ée] depuis|TRAN\.CTAS\.PROP", OWN_TRANSFER),
)


def rule_category(text: str) -> str | None:
    """The category given by a fixed rule ("IMPUESTO ITF" → "Bank fees"), or None."""
    return next((name for pattern, name in BANK_RULES if re.search(pattern, text, re.IGNORECASE)), None)


def key(description: str) -> str:
    """Key for comparing: lowercase, no accents and without what comes after " - ".

    "Ticket Metro - Carlos" → "ticket metro".
    """
    text = unicodedata.normalize("NFKD", description).encode("ascii", "ignore").decode()
    return text.split(" - ")[0].strip().lower()


def _is_transfer_text(k: str) -> bool:
    return k.startswith(("transfer", "virement", "tran."))  # "transfer" also covers "transferencia"


def is_own_name(description: str, own_names: list[str]) -> bool:
    """Is the other side of a transfer myself? ("Transfer to Juan Perez Gomez").

    Each name in OWN_NAMES counts if ALL its words appear, in any order.
    Only the description (the counterparty) is checked, never the bank's full text, because my name
    also appears there as the sender of transfers to other people.
    """
    if not _is_transfer_text(key(description)):
        return False
    words = set(key(description).replace(".", " ").split())
    return any(name and set(key(name).split()) <= words for name in own_names)


class CategorySuggester:
    """Built from my history [(description, category_id), …], it suggests category_ids."""

    def __init__(self, history: list[tuple[str, int]]):
        self.by_key: dict[str, Counter] = defaultdict(Counter)
        self.usage: Counter = Counter()
        for description, category_id in history:
            self.by_key[key(description)][category_id] += 1
            self.usage[category_id] += 1

    def suggest(self, description: str) -> int | None:
        k = key(description)
        if k in self.by_key:
            return self.by_key[k].most_common(1)[0][0]
        if self.by_key:
            match = process.extractOne(k, self.by_key.keys(), scorer=fuzz.token_set_ratio)
            # token_set_ratio gives 100 if one is contained in the other: good for "carrefour" ⊂ "carrefour city",
            # bad for a transfer: "juan" ⊂ "transfer to juan …" says nothing about the category.
            # Transfers only take a ⭐ from an exact match in the history.
            if match and match[1] >= FUZZY_MIN_SCORE and not _is_transfer_text(k):
                return self.by_key[match[0]].most_common(1)[0][0]
        return None

    def order(self, category_ids: list[int], starred: int | None) -> list[int]:
        """Order of the buttons: the ⭐ first and then the ones I use most."""
        rest = sorted((c for c in category_ids if c != starred), key=lambda c: -self.usage[c])
        return ([starred] if starred in category_ids else []) + rest
