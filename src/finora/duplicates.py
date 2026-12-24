"""¿Este movimiento ya lo registré? (plan §6, fase 4)

Regla: **mismo monto (con signo) y moneda, fecha a ±3 días, y mismo medio de pago o uno de los dos
vacío.** El ±3 es porque el banco registra un pago 1-3 días después de la boleta.

Nunca se fusiona ni se descarta solo: esto solo encuentra candidatos y el bot PREGUNTA.

Emparejamiento uno a uno: un movimiento guardado solo puede ser "el duplicado" de un movimiento
nuevo. Así, si el PDF trae dos cargos idénticos de 2,00 € el mismo día y yo tengo uno solo
registrado, el segundo sale como nuevo (y no los dos como duplicados del mismo).
"""

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations
from typing import Protocol

MAX_DAYS = 3


@dataclass
class Candidate:
    date: dt.date
    amount: Decimal  # con signo
    currency: str
    method_id: int | None


class Existing(Protocol):  # una fila de `transactions` (o cualquier cosa con estos campos)
    id: object
    date: dt.date
    amount: Decimal
    currency: str
    payment_method_id: int | None


def _same(c: Candidate, t: Existing, max_days: int) -> bool:
    return (
        t.amount == c.amount
        and t.currency == c.currency
        and abs((t.date - c.date).days) <= max_days
        and (t.payment_method_id is None or c.method_id is None or t.payment_method_id == c.method_id)
    )


def match(candidates: list[Candidate], existing: list[Existing]) -> list[Existing | None]:
    """Para cada candidato, el movimiento guardado que parece ser el mismo (o None).

    Primero empareja los de la misma fecha y después los de ±1-3 días, para que una coincidencia
    exacta no se pierda porque otra aproximada "le ganó" el movimiento.
    """
    result: list[Existing | None] = [None] * len(candidates)
    used: set = set()
    for window in (0, MAX_DAYS):
        for i, c in enumerate(candidates):
            if result[i] is not None:
                continue
            options = [t for t in existing if t.id not in used and _same(c, t, window)]
            if options:
                best = min(options, key=lambda t: abs((t.date - c.date).days))
                result[i] = best
                used.add(best.id)
    return result


# ── Grupos: varios cargos del banco = un solo registro mío ──────────────────────────────
#
# Cuando anotaba a mano, a veces sumaba varios cargos y los anotaba como uno (lavandería
# −2 −2 −1 → "Lavadora −5"). Así que, después del emparejamiento uno a uno, busco
# combinaciones de los cargos que sobran que sumen EXACTAMENTE un registro que sobra.
# Una suma puede coincidir por casualidad: por eso el bot muestra los grupos y pregunta.

GROUP_DAYS = 10  # los cargos de un grupo caen a lo más 10 días antes o después del registro
GROUP_MAX_SIZE = 6
GROUP_MAX_POOL = 18  # límite de cargos a combinar por registro (C(18, 6) ≈ 18 mil sumas: instantáneo)


def _compatible(c: Candidate, t: Existing) -> bool:
    return (
        c.currency == t.currency
        and (c.amount < 0) == (t.amount < 0)
        and abs((c.date - t.date).days) <= GROUP_DAYS
        and (t.payment_method_id is None or c.method_id is None or t.payment_method_id == c.method_id)
    )


def _best_combo(t: Existing, candidates: list[Candidate], taken: set[int]) -> tuple[int, list[int]] | None:
    """El grupo más chico que suma `t` y, entre los de ese tamaño, el más cercano en fecha: (distancia, índices)."""
    distance = {
        i: abs((c.date - t.date).days) for i, c in enumerate(candidates) if i not in taken and _compatible(c, t)
    }
    pool = sorted(distance, key=distance.get)[:GROUP_MAX_POOL]
    for size in range(2, GROUP_MAX_SIZE + 1):
        found = [c for c in combinations(pool, size) if sum(candidates[i].amount for i in c) == t.amount]
        if found:
            best = min(found, key=lambda c: sum(distance[i] for i in c))
            return sum(distance[i] for i in best), sorted(best)
    return None


def find_groups(candidates: list[Candidate], existing: list[Existing]) -> list[tuple[Existing, list[int]]]:
    """(registro, índices de los candidatos que lo suman). Cada candidato entra en un solo grupo.

    Se elige primero, entre TODOS los registros, el grupo más cercano en fecha; después el siguiente.
    Así un registro del 31/12 no se queda con los cargos del 01/01 que eran del registro del 01/01.
    """
    groups: list[tuple[Existing, list[int]]] = []
    taken: set[int] = set()
    left = list(existing)
    while left:
        options = [(found, t) for t in left if (found := _best_combo(t, candidates, taken))]
        if not options:
            break
        (_, combo), t = min(options, key=lambda o: o[0][0])
        taken.update(combo)
        groups.append((t, combo))
        left.remove(t)
    return sorted(groups, key=lambda g: g[0].date)
