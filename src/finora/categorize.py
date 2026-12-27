"""La ⭐: qué categoría sugerir para un movimiento nuevo.

Siempre se pregunta la categoría (plan §2); esto solo decide qué botón va primero con ⭐.
Orden de preferencia:
1. Mi historial con la misma descripción ("lidl" → la categoría que más usé para Lidl).
2. Mi historial con una descripción parecida (similitud difusa con rapidfuzz:
   "Carrefour City" ≈ "Carrefour").
3. La que propuso el LLM, si el mensaje pasó por él.
4. Ninguna: se muestran los botones sin ⭐.

Medido con mi historial (bitácora de la fase 0), los pasos 1 y 2 acertaron el 82 % de las veces cuando había historial.
"""

import re
import unicodedata
from collections import Counter, defaultdict

from rapidfuzz import fuzz, process

FUZZY_MIN_SCORE = 88  # 0-100; por debajo de esto, "parecido" ya no es fiable

# Reglas fijas para los códigos de los bancos: ganan al historial porque son inequívocas.
BANK_RULES = (
    (r"\bITF\b|MANT\. CUENTA|COMMISSIONS|COTISATION|FRAIS|\bFee for\b", "Bank fees"),
    (r"PAG\.T\.PROP\.VISA|DEUDA VISA|PAGO BANCA MOVIL|PAGO DEUDA PENDIENTE", "Credit card payments"),
    # Tarjeta BCP: intereses, comisiones y seguros, que vienen como texto suelto al final del detalle.
    (r"^(?:INTERESES|COMISION (?:POR|ANUAL)|ENVIO FISICO|GASTO MENSUAL)\b", "Bank fees"),
    # Transferencias entre mis cuentas: la referencia que ponen N26/Revolut, o "cuentas propias" del BCP.
    (r"Sent from (?:N26|Revolut|BNP)|Enviada desde|Envoy[ée] depuis|TRAN\.CTAS\.PROP", "Abono -> Tarjeta"),
)


def rule_category(text: str) -> str | None:
    """La categoría que dicta una regla fija ("IMPUESTO ITF" → "Bank fees"), o None."""
    return next((name for pattern, name in BANK_RULES if re.search(pattern, text, re.IGNORECASE)), None)


def key(description: str) -> str:
    """Clave para comparar: minúsculas, sin tildes y sin lo que va tras " - ".

    "Ticket Metro - Carlos" → "ticket metro".
    """
    text = unicodedata.normalize("NFKD", description).encode("ascii", "ignore").decode()
    return text.split(" - ")[0].strip().lower()


def _is_transfer_text(k: str) -> bool:
    return k.startswith(("virement", "transferencia", "tran."))


def is_own_name(description: str, own_names: list[str]) -> bool:
    """¿La contraparte de una transferencia soy yo? ("Virement a Juan Perez Gomez").

    Cada nombre de OWN_NAMES cuenta si TODAS sus palabras aparecen, en cualquier orden.
    Se mira solo la descripción (la contraparte), nunca el texto completo del banco, porque
    ahí aparece mi nombre también como emisor de las transferencias a otras personas.
    """
    if not _is_transfer_text(key(description)):
        return False
    words = set(key(description).replace(".", " ").split())
    return any(name and set(key(name).split()) <= words for name in own_names)


class CategorySuggester:
    """Se construye con mi historial [(descripción, category_id), …] y sugiere category_ids."""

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
            # token_set_ratio da 100 si una está contenida en la otra: bien para "carrefour" ⊂ "carrefour city",
            # mal para una transferencia: "juan" ⊂ "virement a juan …" no dice nada de la categoría.
            # Las transferencias solo toman ⭐ del historial exacto.
            if match and match[1] >= FUZZY_MIN_SCORE and not _is_transfer_text(k):
                return self.by_key[match[0]].most_common(1)[0][0]
        return None

    def order(self, category_ids: list[int], starred: int | None) -> list[int]:
        """Orden de los botones: la ⭐ primero y luego las que más uso."""
        rest = sorted((c for c in category_ids if c != starred), key=lambda c: -self.usage[c])
        return ([starred] if starred in category_ids else []) + rest
