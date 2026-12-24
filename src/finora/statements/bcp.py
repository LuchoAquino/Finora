"""BCP, cuenta de ahorros (soles). Una página por mes.

- Las palabras de cada fila se juntan por su altura `y`. Una fila de movimiento empieza con
  una fecha tipo "04NOV".
- Cargo o abono lo dice la **columna** del monto: los cargos terminan en x≈426 y los abonos en
  x≈562. El PDF no trae signos: la posición es el signo.
- Verificación: SALDO ANTERIOR + movimientos = SALDO final de la página.
"""

import datetime as dt
import re
from decimal import Decimal

import pymupdf

from finora.statements.base import Period, Statement, StatementLine

MONTHS = {"ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AGO": 8, "SET": 9, "SEP": 9,
          "OCT": 10, "NOV": 11, "DIC": 12}  # fmt: skip
ROW_DATE = re.compile(r"^(\d{2})([A-Z]{3})$")
PERIOD = re.compile(r"^\d{2}/\d{2}/\d{2}$")
AMOUNT = re.compile(r"^\d{1,3}(,\d{3})*\.\d{2}$")
COLUMN_SPLIT_X = 470  # entre el borde derecho de "cargos" (~426) y el de "abonos" (~562)

# Códigos del BCP (inicio del texto) → descripción legible. El texto original queda en `raw`.
NAMES = {
    "PAG.T.PROP.VISA": "Pago tarjeta Visa (BCP Crédito)",
    "DEUDA VISA": "Pago tarjeta Visa (BCP Crédito)",
    "IMPUESTO ITF": "Impuesto ITF",
    "MANT. CUENTA": "Mantenimiento de cuenta",
    "TRANSF.BCO.CITIBAN": "Transferencia Citibank",
    "TRANSF.BCO.INTERBA": "Transferencia Interbank",
    "TRAN.CTAS.TERC": "Transferencia de terceros",
}


def describe(raw: str) -> str:
    return next((name for code, name in NAMES.items() if raw.startswith(code)), raw)


def money(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _lines(page: pymupdf.Page) -> list[list[tuple]]:
    rows: dict[int, list[tuple]] = {}
    for word in page.get_text("words"):
        rows.setdefault(round(word[1]), []).append(word)
    return [sorted(ws, key=lambda w: w[0]) for _, ws in sorted(rows.items())]


def _parse_page(page: pymupdf.Page) -> tuple[Period, list[StatementLine]] | None:
    words = page.get_text("words")
    dates = [w[4] for w in words if PERIOD.match(w[4])]
    if len(dates) < 2:
        return None  # una página sin periodo (anexos, avisos)
    start, end = (dt.date(2000 + int(y), int(m), int(d)) for d, m, y in (x.split("/") for x in dates[:2]))

    opening = closing = None
    lines: list[StatementLine] = []
    for row in _lines(page):
        texts = [w[4] for w in row]
        if texts[:2] == ["SALDO", "ANTERIOR"]:
            opening = money(texts[-1])
        elif texts == ["SALDO"]:
            # El saldo final está a la derecha, unos puntos más arriba que la palabra "SALDO".
            saldo_y = row[0][1]
            closing = next(
                money(w[4]) for w in words if AMOUNT.match(w[4]) and w[0] > COLUMN_SPLIT_X and abs(w[1] - saldo_y) < 15
            )
        elif (match := ROW_DATE.match(texts[0])) and AMOUNT.match(texts[-1]):
            day, month = int(match[1]), MONTHS[match[2]]
            year = end.year if month <= end.month else end.year - 1
            raw = " ".join(w[4] for w in row if 120 < w[0] < 270)  # entre la fecha valor y las marcas
            sign = 1 if row[-1][2] > COLUMN_SPLIT_X else -1
            amount = sign * money(row[-1][4])
            if amount:  # "MANT. CUENTA S/ 0.00" no es un movimiento
                lines.append(StatementLine(dt.date(year, month, day), describe(raw), raw, amount))
    if opening is None or closing is None:
        return None
    return Period(start, end, opening, closing, sum((ln.amount for ln in lines), Decimal(0))), lines


def parse(doc: pymupdf.Document) -> Statement:
    statement = Statement(bank="BCP", currency="PEN")
    for page in doc:
        if parsed := _parse_page(page):
            period, lines = parsed
            statement.periods.append(period)
            statement.lines += lines
    return statement
