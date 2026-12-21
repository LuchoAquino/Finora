"""La ⭐: qué categoría sugerir para un movimiento nuevo.

Siempre se pregunta la categoría (plan §2); esto solo decide qué botón va primero con ⭐.
Orden de preferencia:
1. Mi historial con la misma descripción ("lidl" → la categoría que más usé para Lidl).
2. Mi historial con una descripción parecida (similitud difusa con rapidfuzz:
   "Carrefour City" ≈ "Carrefour").
3. La que propuso el LLM, si el mensaje pasó por él.
4. Ninguna: se muestran los botones sin ⭐.

En el spike de la fase 0, los pasos 1 y 2 acertaron el 82 % de las veces cuando había historial.
"""

import unicodedata
from collections import Counter, defaultdict

from rapidfuzz import fuzz, process

FUZZY_MIN_SCORE = 88  # 0-100; por debajo de esto, "parecido" ya no es fiable


def key(description: str) -> str:
    """Clave para comparar: minúsculas, sin tildes y sin lo que va tras " - ".

    "Ticket Metro - Carlos" → "ticket metro".
    """
    text = unicodedata.normalize("NFKD", description).encode("ascii", "ignore").decode()
    return text.split(" - ")[0].strip().lower()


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
            if match and match[1] >= FUZZY_MIN_SCORE:
                return self.by_key[match[0]].most_common(1)[0][0]
        return None

    def order(self, category_ids: list[int], starred: int | None) -> list[int]:
        """Orden de los botones: la ⭐ primero y luego las que más uso."""
        rest = sorted((c for c in category_ids if c != starred), key=lambda c: -self.usage[c])
        return ([starred] if starred in category_ids else []) + rest
