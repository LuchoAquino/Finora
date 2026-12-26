"""La regla de duplicados (docs/plan.md §4): mismo monto y moneda, ±3 días, mismo medio o uno vacío."""

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from finora.duplicates import Candidate, match

D = dt.date(2026, 1, 12)
N26, BNP = 1, 2


@dataclass
class Tx:
    id: int
    date: dt.date
    amount: Decimal
    currency: str = "EUR"
    payment_method_id: int | None = N26


def cand(amount, days=0, method=N26, currency="EUR"):
    return Candidate(D + dt.timedelta(days=days), Decimal(amount), currency, method)


def test_same_amount_within_three_days():
    existing = [Tx(1, D, Decimal("-21.11"))]
    assert match([cand("-21.11", days=2)], existing) == existing
    assert match([cand("-21.11", days=4)], existing) == [None]  # fuera de la ventana
    assert match([cand("21.11")], existing) == [None]  # el signo cuenta: un ingreso no es este gasto
    assert match([cand("-21.11", currency="USD")], existing) == [None]


def test_method_must_agree_unless_one_is_empty():
    assert match([cand("-5", method=BNP)], [Tx(1, D, Decimal("-5"))]) == [None]
    assert match([cand("-5", method=None)], [Tx(1, D, Decimal("-5"))])[0].id == 1
    assert match([cand("-5")], [Tx(1, D, Decimal("-5"), payment_method_id=None)])[0].id == 1


def test_one_to_one_pairing():
    """Dos cargos idénticos en el PDF y uno solo registrado: el segundo es nuevo."""
    existing = [Tx(1, D, Decimal("-2"))]
    assert [m and m.id for m in match([cand("-2"), cand("-2")], existing)] == [1, None]


def test_exact_date_wins_over_nearby():
    # El de ayer no debe "robarle" al de hoy el movimiento guardado hoy.
    existing = [Tx(1, D, Decimal("-3")), Tx(2, D - dt.timedelta(days=2), Decimal("-3"))]
    result = match([cand("-3", days=-1), cand("-3")], existing)
    assert [m.id for m in result] == [2, 1]


def test_groups_several_charges_into_one_record():
    """Lavandería −2 −2 −1 anotada como "Lavadora −5"."""
    from finora.duplicates import find_groups

    charges = [cand("-2"), cand("-2", days=1), cand("-1", days=2), cand("-4.20")]
    groups = find_groups(charges, [Tx(9, D, Decimal("-5"))])
    assert [(t.id, idx) for t, idx in groups] == [(9, [0, 1, 2])]


def test_groups_respect_window_sign_and_method():
    from finora.duplicates import find_groups

    assert find_groups([cand("-2"), cand("-3", days=11)], [Tx(9, D, Decimal("-5"))]) == []  # fuera de los 10 días
    assert find_groups([cand("2"), cand("-7")], [Tx(9, D, Decimal("-5"))]) == []  # no mezcla ingresos y gastos
    assert find_groups([cand("-2", method=BNP), cand("-3", method=BNP)], [Tx(9, D, Decimal("-5"))]) == []
    # Un cargo entra en un solo grupo.
    groups = find_groups([cand("-2"), cand("-3")], [Tx(8, D, Decimal("-5")), Tx(9, D, Decimal("-5"))])
    assert len(groups) == 1


def test_groups_prefer_the_closest_record():
    """Registros del 31/12 y del 01/01, cargos solo el 01/01: el grupo es del 01/01."""
    from finora.duplicates import find_groups

    jan1 = cand("-2", days=1), cand("-1", days=1)
    records = [Tx(8, D, Decimal("-3")), Tx(9, D + dt.timedelta(days=1), Decimal("-3"))]
    assert [(t.id, idx) for t, idx in find_groups(list(jan1), records)] == [(9, [0, 1])]
